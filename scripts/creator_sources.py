"""Offline review queue for artwork changes on known, unambiguous accounts."""
import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from io import BytesIO

import requests
from PIL import Image, ImageChops, ImageStat

from . import creator_pixiv as pixiv
from .creator_banners import read_only

_FANBOX = re.compile(r'https://([a-z0-9][a-z0-9-]{0,62})\.fanbox\.cc/?', re.I)
_SITES = {'Pixiv': pixiv._PROFILE, 'FANBOX': _FANBOX}


def _targets(rows, live, protected):
    owners = Counter()
    names = Counter(pixiv._name(row['name']) for row in rows.values())
    profiles = {}
    for key, row in rows.items():
        urls = [u for _, u in row['primary']] + [u for u, _ in row['urls']]
        urls.extend([row.get('review', {}).get('url') or '', row.get('banner_url') or ''])
        profiles[key] = {}
        for site, pattern in _SITES.items():
            accounts = {m[1].lower() for u in urls if (m := pattern.fullmatch(u))}
            owners.update((site, a) for a in accounts)
            primary = {m[1].lower() for s, u in row['primary'] if s == site and (m := pattern.fullmatch(u))}
            if len(primary) == 1 and primary == accounts:
                profiles[key][site] = primary.pop()
    for key, sites in profiles.items():
        row = rows[key]
        review = row.get('review', {})
        if (key in protected or names[pixiv._name(row['name'])] != 1
                or not live.intersection(row['books']) or row.get('candidate')
                or row.get('decision') or row.get('skip_banner') or review.get('alternative')
                or review.get('banner') or review.get('status') not in (None, 'accepted', 'missing')):
            continue
        for site, account in sites.items():
            if owners[site, account] != 1:
                continue
            # The separate Pixiv job owns missing artwork on author profiles.
            if site == 'Pixiv' and row['kind'] == '作者' and not (row.get('image') and row.get('banner')):
                continue
            yield (key, site, account), sites.get('Pixiv')


def _links(session, site, account, uid, row):
    if site == 'Pixiv':
        session.headers.pop('Origin', None)
        session.headers['Referer'] = pixiv._ORIGIN
        url = pixiv._ORIGIN + 'ajax/user/' + account + '?full=1'
        user = json.loads(pixiv._get(session, url, 512000))['body']
        background = user.get('background') or {}
        urls = (user.get('imageBig'), None if background.get('isPrivate') else background.get('url'))
    else:
        session.headers.update({'Origin': 'https://www.fanbox.cc', 'Referer': 'https://www.fanbox.cc/'})
        url = 'https://api.fanbox.cc/creator.get?creatorId=' + account
        body = json.loads(pixiv._get(session, url, 512000))['body']
        if body['creatorId'].lower() != account or body.get('isPrivate'):
            return None
        user = body['user']
        urls = (user.get('iconUrl'), body.get('coverImageUrl'))
    owner = str(user['userId'])
    names = {pixiv._name(n) for n in [row['name']] + row.get('aliases', []) if n}
    if (user.get('isPrivate') or not re.fullmatch('[1-9][0-9]{0,14}', owner)
            or (uid and uid != owner) or pixiv._name(user['name']) not in names):
        return None
    return owner, dict(zip(('image', 'banner'), urls))


def _fanbox_picture(session, url, uid, field):
    banner = field == 'banner'
    path = 'creator/' + uid + '/cover/' if banner else 'user/' + uid + '/icon/'
    pattern = (r'https://pixiv\.pximg\.net/(?:c/[0-9x_a-z]+/)?fanbox/public/images/'
               + path + r'[a-zA-Z0-9_-]{1,128}\.(?:jpg|jpeg|png|webp)')
    if not isinstance(url, str) or not re.fullmatch(pattern, url):
        return None
    data = pixiv._get(session, url, 9000000)
    with Image.open(BytesIO(data), formats=('JPEG', 'PNG', 'WEBP')) as im:
        w, h = im.size
        if w * h > 16000000 or getattr(im, 'is_animated', False):
            return None
        if banner and (w < 800 or h < 220 or w < h * 1.45):
            return None
        if not banner and (w != h or w < 96):
            return None
        if ImageStat.Stat(im.convert('L')).stddev[0] <= 10:
            return None
        return hashlib.sha256(data).hexdigest(), Image.MIME[im.format], data


def _sample(data):
    with Image.open(BytesIO(data)) as im:
        return im.width * im.height, im.convert('RGB').resize((32, 32))


def _probe(session, target, uid, row, known):
    _, site, account = target
    identity = _links(session, site, account, uid, row)
    if not identity:
        known.clear()
        return 'identity', {'image': None, 'banner': None}
    owner, links = identity
    fetch = pixiv._picture if site == 'Pixiv' else _fanbox_picture
    changes = {}
    status = 'ok'
    for field, url in links.items():
        # Both CDNs version media URLs. Skip byte downloads for unchanged references.
        stamp = hashlib.sha256(json.dumps([url, row.get(field)]).encode()).hexdigest()
        if known.get(field) == stamp:
            continue
        try:
            changes[field] = fetch(session, url, owner, field) if url else None
            known[field] = stamp
        except pixiv._FETCH_ERRORS as error:
            status = str(getattr(getattr(error, 'response', None), 'status_code', 'error'))
            if status == '404':
                changes[field] = None
                known.pop(field, None)
            if status in ('429', '403'):
                break
    return status, changes


def _prepare(db):
    db.execute('CREATE TABLE IF NOT EXISTS source_checks(key TEXT,site TEXT,account TEXT,checked INTEGER,'
               'after_time INTEGER,status TEXT,stamps TEXT,PRIMARY KEY(key,site,account))')
    db.execute('CREATE TABLE IF NOT EXISTS source_candidates(key TEXT,field TEXT,site TEXT,account TEXT,'
               'original TEXT,hash TEXT,quality TEXT,checked INTEGER,PRIMARY KEY(key,field,site))')
    db.execute('CREATE TABLE IF NOT EXISTS source_photos(hash TEXT PRIMARY KEY,mime TEXT,image BLOB)')


def _stage(db, catalog, target, row, changes, now):
    key, site, account = target
    count = 0
    for field, media in changes.items():
        db.execute('DELETE FROM source_candidates WHERE key=? AND field=? AND site=?', (key, field, site))
        previous = row.get(field) or ''
        if not media or media[0] == previous:
            continue
        original = catalog.execute('SELECT image FROM photos WHERE hash=?', (previous,)).fetchone()
        new, sample = _sample(media[2])
        old = 0
        if original:
            old, before = _sample(original[0])
            # Ignore resized/recompressed copies of the same art.
            if new < old or max(ImageStat.Stat(ImageChops.difference(before, sample)).mean) < 2:
                continue
        quality = 'missing' if not old else 'larger' if new > old else 'changed'
        db.execute('INSERT OR IGNORE INTO source_photos VALUES (?,?,?)', media)
        db.execute('INSERT INTO source_candidates VALUES (?,?,?,?,?,?,?,?)',
                   (key, field, site, account, previous, media[0], quality, now))
        count += 1
    return count


def refresh_sources(catalog, library, edits, state, *, limit=6, guard=None, key=None, pause=None, retry_only=False):
    """Check the oldest eligible accounts; only stage changes for later review."""
    stats = dict(checked=0, staged=0, failed=0, unchanged=0, protected=0, identity=0)
    metadata = library / 'metadata.db'
    if limit <= 0:
        return stats
    if state.is_symlink() or (state.exists() and any(state.samefile(p) for p in (catalog, metadata, edits) if p.exists())):
        raise ValueError('A separate creator state database is required')
    with read_only(catalog) as reader:
        data = dict(reader.execute("SELECT key,value FROM directory WHERE key IN ('profiles','books')"))
    rows, books = json.loads(data['profiles']), json.loads(data['books'])
    with read_only(metadata) as reader:
        live = {i for i, uuid in reader.execute('SELECT id,uuid FROM books')
                if uuid and books.get(str(i), {}).get('uuid') == uuid}
    targets = dict(_targets(rows, live, pixiv._protected(edits)))
    now = int(time.time())
    cache = catalog.with_name('creators.pixiv.db')
    retry = {}
    if cache.is_file() and not cache.is_symlink():
        with read_only(cache) as reader:
            if reader.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='retry'").fetchone():
                retry = dict(reader.execute('SELECT uid,after_time FROM retry WHERE after_time>?', (now,)))
    with closing(sqlite3.connect(state, timeout=1)) as db, requests.Session() as session:
        session.trust_env = False
        session.headers.update({'User-Agent': 'Calibre-Web/creator-review-1.0', 'Accept-Encoding': 'identity'})
        _prepare(db)
        if not retry_only:
            with db:
                for who, field, site, account, old in db.execute(
                        'SELECT key,field,site,account,original FROM source_candidates').fetchall():
                    if (who, site, account) not in targets or old != (rows[who].get(field) or ''):
                        db.execute('DELETE FROM source_candidates WHERE key=? AND site=? AND field=?', (who, site, field))
                        db.execute('DELETE FROM source_checks WHERE key=? AND site=? AND account=?', (who, site, account))
        checks = {tuple(item[:3]): item[3:] for item in db.execute(
            'SELECT key,site,account,after_time,stamps,status FROM source_checks')}
        for target in sorted(targets, key=lambda t: (checks.get(t, (0,))[0], t)):
            who, site, account = target
            if stats['checked'] >= limit:
                break
            if (key and key != who) or checks.get(target, (0,))[0] > now:
                continue
            # A retry must not advance the daily queue or override identity checks.
            if retry_only and (target not in checks or checks[target][2] in ('ok', 'identity', 'protected')):
                continue
            if site == 'Pixiv' and ('*' in retry or account in retry):
                continue
            if pause and (reason := pause()):
                stats['paused'] = reason
                break
            if guard:
                guard()
            with db:
                # A short lease keeps parallel scans off this account without locking during HTTP.
                if db.execute("SELECT 1 FROM source_checks WHERE site=? AND status IN ('403','429') "
                              "AND after_time>?", (site, now)).fetchone():
                    continue
                if not db.execute("INSERT INTO source_checks VALUES (?,?,?,?,?,'busy','{}') "
                                  "ON CONFLICT(key,site,account) DO UPDATE SET after_time=excluded.after_time, "
                                  "status='busy' WHERE after_time<=?", (*target, now, now + 300, now)).rowcount:
                    continue
            if stats['checked']:
                time.sleep(0.6)
            stats['checked'] += 1
            stamps = json.loads(checks.get(target, (0, '{}'))[1])
            row = rows[who]
            try:
                status, changes = _probe(session, target, targets[target], row, stamps)
            except pixiv._FETCH_ERRORS as error:
                status = str(getattr(getattr(error, 'response', None), 'status_code', 'error'))
                changes = {}
                if status == '404':
                    stamps.clear()
                    changes = {'image': None, 'banner': None}
            if guard:
                guard()
            with read_only(catalog) as reader, db:
                manual = who in pixiv._protected(edits)
                if manual:
                    db.execute('DELETE FROM source_candidates WHERE key=?', (who,))
                    db.execute("UPDATE source_checks SET stamps='{}' WHERE key=?", (who,))
                if (manual or
                        reader.execute("SELECT value FROM directory WHERE key='profiles'").fetchone()[0] != data['profiles']):
                    stats['protected'] += 1
                    stamps, changes = {}, {}
                    if status == 'ok':
                        status = 'protected'
                staged = _stage(db, reader, target, row, changes, now)
                stats['staged'] += staged
                stats['identity'] += status == 'identity'
                stats['failed'] += status not in ('ok', 'protected', 'identity')
                stats['unchanged'] += not staged and status == 'ok'
                delay = 30 if status in ('ok', '404', 'identity') else 1
                db.execute('UPDATE source_checks SET checked=?,after_time=?,status=?,stamps=? '
                           'WHERE key=? AND site=? AND account=?',
                           (now, now + delay * pixiv._DAY, status, json.dumps(stamps), *target))
        if not retry_only:
            with db:
                db.execute('DELETE FROM source_photos WHERE hash NOT IN (SELECT hash FROM source_candidates)')
    return stats
