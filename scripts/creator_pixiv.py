"""Opt-in, offline gap filling for unambiguous primary Pixiv accounts."""
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter
from contextlib import closing
from io import BytesIO

import requests
from PIL import Image, ImageStat

from .creator_banners import read_only

_PROFILE = re.compile(r'https?://(?:www\.)?pixiv\.net/(?:[a-z]{2}/)?(?:users/|member\.php\?id=)'
                      r'([1-9][0-9]{0,14})/?(?:[?&#]\S*)?', re.IGNORECASE)
_ORIGIN = 'https://www.pixiv.net/'
_DAY = 86400
_FETCH_ERRORS = (requests.RequestException, OSError, ValueError, KeyError, TypeError,
                 AttributeError, Image.DecompressionBombError, SyntaxError)


def _name(value):
    return ''.join(unicodedata.normalize('NFKC', value).casefold().split())


def _protected(path):
    if not path.is_file():
        return set()
    with read_only(path) as cx:
        tables = {name for name, in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        protected = {key for table in ('edits', 'banner_choices', 'backgrounds', 'creator_undo') if table in tables
                     for key, in cx.execute('SELECT key FROM ' + table)}
        if 'creator_merges' in tables:
            for pair in cx.execute('SELECT alias,canonical FROM creator_merges'):
                protected.update(pair)
        return protected


def _targets(profiles, live, protected):
    owners = Counter()
    accounts = {}
    names = Counter(_name(row['name']) for row in profiles.values())
    for key, row in profiles.items():
        links = [u for _, u in row['primary']] + [u for u, _ in row['urls']]
        links.extend([row.get('review', {}).get('url') or '', row.get('banner_url') or ''])
        accounts[key] = {m[1] for u in links if (m := _PROFILE.fullmatch(u))}
        owners.update(accounts[key])
    for key, row in profiles.items():
        review = row.get('review', {})
        if (key in protected or row['kind'] != '作者' or row.get('candidate') or row.get('skip_banner')
                or row.get('decision') or review.get('status') not in (None, 'accepted', 'missing')
                or review.get('banner') or review.get('alternative') or not live.intersection(row['books'])
                or (row.get('image') and row.get('banner')) or names[_name(row['name'])] != 1):
            continue
        sources = [u for site, u in row['primary'] if site == 'Pixiv']
        match = _PROFILE.fullmatch(sources[0]) if len(sources) == 1 else None
        if match and len(accounts[key]) == 1 and owners[match[1]] == 1:
            yield key, match[1]


def _get(session, url, maximum):
    with session.get(url, timeout=(3, 5), stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            raise requests.HTTPError(response=response)
        data = bytearray()
        for chunk in response.iter_content(65536):
            if len(data) + len(chunk) > maximum:
                raise ValueError("Oversized Pixiv response")
            data.extend(chunk)
        return bytes(data)


def _picture(session, url, uid, field):
    banner = field == 'banner'
    path = r'c/1920x960_80_a2_g5/background' if banner else 'user-profile'
    token = uid if banner else r'[0-9]+'
    pattern = (r'https://i\.pximg\.net/' + path + r'/img/[0-9]{4}/(?:[0-9]{2}/){5}' +
               token + r'_[a-fA-F0-9]+(?:_[0-9]+)?\.(?:jpg|jpeg|png|webp)')
    if not isinstance(url, str) or not re.fullmatch(pattern, url):
        return None
    data = _get(session, url, 9000000)
    with Image.open(BytesIO(data), formats=('JPEG', 'PNG', 'WEBP')) as image:
        width, height = image.size
        if width * height > 16000000 or getattr(image, 'is_animated', False):
            return None
        if banner and (width < 800 or height < 220 or width < height * 1.45):
            return None
        if not banner and (width < 96 or width != height):
            return None
        if ImageStat.Stat(image.convert('L')).stddev[0] <= 10:
            return None
        return hashlib.sha256(data).hexdigest(), Image.MIME[image.format], data


def _fetch(session, uid, row):
    raw = _get(session, _ORIGIN + 'ajax/user/' + uid + '?full=1', 512000)
    user = json.loads(raw)['body']
    if user.get('isPrivate') or str(user['userId']) != uid or _name(user['name']) not in {
            _name(n) for n in [row['name']] + row.get('aliases', []) if n}:
        return {}, []
    result = {}
    failures = []
    background = user.get('background') or {}
    urls = {'image': user.get('imageBig'), 'banner': None if background.get('isPrivate') else background.get('url')}
    for field, url in urls.items():
        if url and not row.get(field):
            try:
                media = _picture(session, url, uid, field)
            except _FETCH_ERRORS as exc:
                code = getattr(getattr(exc, 'response', None), 'status_code', None)
                failures.append(code)
                if code in (403, 429):
                    break
                continue
            if media:
                result[field] = media
    return result, failures


def _publish(catalog, edits, original, profiles, changes, report):
    # No write transaction or lock on the live catalog while fetching or decoding.
    with closing(sqlite3.connect(catalog.resolve().as_uri() + '?mode=rw', uri=True)) as cx, cx:
        cx.execute('BEGIN IMMEDIATE')
        if cx.execute("SELECT value FROM directory WHERE key='profiles'").fetchone()[0] != original:
            raise ValueError('Creator catalog changed during Pixiv refresh')
        protected = _protected(edits)
        for key, (uid, media) in changes.items():
            if key in protected:
                continue
            row = profiles[key]
            page = _ORIGIN + 'users/' + uid
            for field, photo in media.items():
                cx.execute('INSERT OR IGNORE INTO photos(hash,mime,image) VALUES (?,?,?)', photo)
                if field == 'banner':
                    row.update(banner=photo[0], banner_url=page, platform='Pixiv', badge=False, focus='50% 40%')
                    report['banners'] += 1
                else:
                    row.update(image=photo[0], portrait_source='Pixiv', candidate=False, status='有頭像')
                    row['review'] = dict(row.get('review', {}), status='accepted', face=photo[0],
                                         source='Pixiv', url=page, note='主要 Pixiv 帳號及公開署名相符')
                    report['portraits'] += 1
            report['written'] += 1
        if report['written']:
            cx.execute("UPDATE directory SET value=? WHERE key='profiles'", (json.dumps(profiles, ensure_ascii=False),))


def refresh_creator_pixiv(catalog, library, edits, cache, *, limit=12, guard=None, pause=None):
    """Fill missing images only. The presence of a dedicated cache file opts in."""
    report = dict(checked=0, written=0, portraits=0, banners=0, failed=0)
    if cache.is_symlink() or not cache.is_file() or limit <= 0:
        return report
    metadata = library / 'metadata.db'
    if any(cache.samefile(p) for p in (catalog, metadata, edits) if p.exists()):
        raise ValueError('Pixiv cache must be a separate database')
    with read_only(catalog) as cx:
        directory = dict(cx.execute("SELECT key,value FROM directory WHERE key IN ('profiles','books')"))
    profiles, books = json.loads(directory['profiles']), json.loads(directory['books'])
    with read_only(metadata) as cx:
        live = {b for b, uuid in cx.execute('SELECT id,uuid FROM books')
                if uuid and books.get(str(b), {}).get('uuid') == uuid}
    targets = dict(_targets(profiles, live, _protected(edits)))
    now = int(time.time())
    deadline = time.monotonic() + 45
    changes = {}
    # Serialize concurrent refreshes using only this job's private retry cache.
    with closing(sqlite3.connect(cache, timeout=1)) as state, state, requests.Session() as session:
        session.trust_env = False
        session.headers.update({'User-Agent': 'Calibre-Web/author-audit-1.0 (https://github.com/ch010060/calibre-web)',
                                'Referer': _ORIGIN, 'Accept-Encoding': 'identity'})
        state.execute('BEGIN IMMEDIATE')
        state.execute('CREATE TABLE IF NOT EXISTS retry(uid TEXT PRIMARY KEY, after_time INTEGER)')
        retry = dict(state.execute('SELECT uid,after_time FROM retry'))
        if retry.get('*', 0) > now:
            report['cooldown'] = len(targets)
            return report
        cooling = sum(retry.get(uid, 0) > now for uid in targets.values())
        if cooling:
            report['cooldown'] = cooling
        for key, uid in sorted(targets.items(), key=lambda item: (retry.get(item[1], 0), item[0])):
            if report['checked'] >= limit or time.monotonic() > deadline or retry.get(uid, 0) > now:
                break
            if guard:
                guard()
            if report['checked']:
                time.sleep(0.6)
            if pause and (reason := pause()):
                report['paused'] = reason
                break
            report['checked'] += 1
            delay = 30 * _DAY
            try:
                media, failures = _fetch(session, uid, profiles[key])
            except _FETCH_ERRORS as exc:
                media, failures = {}, [getattr(getattr(exc, 'response', None), 'status_code', None)]
            if media:
                changes[key] = uid, media
            if failures:
                report['failed'] += 1
                if any(code in (403, 429) for code in failures):
                    state.execute('INSERT OR REPLACE INTO retry VALUES (?,?)', ('*', now + _DAY))
                    break
                if any(code != 404 for code in failures):
                    delay = _DAY
            state.execute('INSERT OR REPLACE INTO retry VALUES (?,?)', (uid, now + delay))
        if changes:
            if guard:
                guard()
            _publish(catalog, edits, directory['profiles'], profiles, changes, report)
    return report
