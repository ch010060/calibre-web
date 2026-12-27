"""Admin-only views of queued creator changes. No remote calls on a page request."""
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from flask import abort, flash, redirect, request, url_for

from . import creator_directory as directory


def state_path():
    path = directory.sidecar('discovery')
    return path if path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1 else None


def read(path):
    return closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1))


def _tables(db):
    return {n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _runs():
    from . import config, ub
    from .tasks import maintenance_history

    history = maintenance_history.history(ub.app_DB_path, getattr(config, 'config_calibre_uuid', None))
    for day in reversed(history):
        result = day.get('creator_discovery', {})
        if not result:
            continue
        sources = result.get('sources', {})
        scan = result.get('discovery', {})
        errors = sum('error' in v for v in result.values() if isinstance(v, dict))
        yield dict(time=day['time'], checked=scan.get('checked', 0) + sources.get('checked', 0),
                   identity=sources.get('identity', 0),
                   failed=scan.get('failed', 0) + sources.get('failed', 0) + errors + int('error' in result),
                   staged=scan.get('candidates', 0) + sources.get('staged', 0), queued=scan.get('queued', 0),
                   retired=result.get('photos', {}).get('retired', 0),
                   deferred=result.get('deferred') or result.get('busy'))


def _media_keys(name):
    path = directory.sidecar(name)
    if path.is_file():
        with read(path) as db:
            if name in _tables(db):
                return {key for key, in db.execute('SELECT key FROM ' + name)}
    return set()


def overview(people, path, detail):
    from .creator_review import PENDING, status
    rows = list(people.values())
    health = dict(total=len(rows), authors=sum(r['kind'] == '作者' for r in rows),
                  circles=sum(r['kind'] == '社團' for r in rows),
                  pending=sum(status(r) in PENDING and not r.get('skip_banner') for r in rows),
                  missing=sum(status(r) == 'missing' and r['kind'] == '作者' and not r.get('skip_banner') for r in rows),
                  manual=sum(bool(r.get('revision')) for r in rows), enabled=bool(path))
    if not detail:
        return health
    generated = people.keys() & _media_keys('banners')
    health.update(generated=len(generated), backdrops=len(people.keys() & _media_keys('backdrops')),
                  native=sum(bool(row.get('banner') and not row.get('badge')) for k, row in people.items()
                             if k not in generated), runs=list(_runs()), sources=[])
    if path:
        with read(path) as db:
            if 'source_checks' in _tables(db):
                for site, result, count, latest in db.execute(
                        'SELECT site,status,count(*),max(checked) FROM source_checks GROUP BY site,status'):
                    health['sources'].append(dict(site=site, status=result, count=count,
                                                  checked=datetime.fromtimestamp(latest).strftime('%Y-%m-%d %H:%M')))
    for site in ('Pixiv', 'FANBOX'):
        if not any(row['site'] == site for row in health['sources']):
            health['sources'].append(dict(site=site, status='尚未檢查', count=0, checked='—'))
    return health


def _author(people, key, titles):
    row = people.get(key)
    if not row or row['kind'] != '作者':
        abort(404)
    return dict(key=key, name=row['name'], aliases=row['aliases'], count=sum(b in titles for b in row['books']),
                face_url=url_for('web.creator_portrait', key=key) if row.get('image') else None,
                source=row.get('portrait_source', ''),
                banner_url=url_for('web.creator_banner', key=key) if row.get('banner') else None)


def _pair(people, left, right, reason, ignored=False):
    return dict(left=left, right=right, left_name=people[left]['name'], right_name=people[right]['name'],
                reason=reason, ignored=ignored)


def _token(*fields):
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def proposals(path, people, titles, data):
    suggestions, pairs = {}, {}
    if not path:
        return suggestions, pairs
    with read(path) as db:
        db.execute('BEGIN')
        tables = _tables(db)
        hidden = {v for v, in db.execute('SELECT id FROM dismissed')} if 'dismissed' in tables else set()
        if 'discovery_candidates' in tables:
            entries = db.execute(
                    'SELECT book,key,kind,value,evidence,uuid FROM discovery_candidates JOIN discovery_books USING(book) '
                    'ORDER BY book DESC').fetchall()
            new = {str(b): {'uuid': uid} for b, *_, uid in entries if str(b) not in data['books']}
            extra = directory.visible({'books': new}, [int(b) for b in new]) if new else {}
            for book, key, kind, value, proof, uid in entries:
                if book not in extra and (book not in titles or data['books'].get(str(book), {}).get('uuid') != uid):
                    continue
                row = people.get(key)
                if key in data.get('redirects', {}) or (key in data['profiles'] and not row):
                    continue
                page = json.loads(proof).get('page', 0)
                if kind == 'merge':
                    if row and value in people and key != value:
                        reason = f'#{book} 第 {page} 頁' if page else f'#{book} 書目'
                        pairs[tuple(sorted((key, value)))] = _pair(people, key, value, reason)
                    continue
                record = data['books'].get(str(book), {})
                if kind == 'new_author' and key.startswith('a') and key[1:] in data['original']:
                    continue
                if kind == 'circle' and any(directory.fold(value) in data['profiles'][group]['terms']
                                            for group in record.get('circles', ()) if group in data['profiles']):
                    continue
                if kind in ('alias', 'rename', 'new_author') and row and directory.fold(value) in row['terms']:
                    continue
                if kind == 'account' and (not directory.public_link([value]) or
                                          (row and value in row.get('extra_links', ()))):
                    continue
                tag = _token(key, kind, value, book, uid, proof)
                if tag not in hidden:
                    version = _token(tag, row and row.get('revision'))
                    suggestions[version] = dict(id=version, tag=tag, key=key, name=row['name'] if row else
                                                extra.get(book) or titles[book],
                                                kind=kind, value=value, page=page, book=book, photo_url=None,
                                                current_url=None, quality='', can_apply=bool(row and kind in
                                                ('account', 'alias', 'rename') and not row.get('skip_banner')))
        if 'ignored_pairs' in tables:
            for a, b in db.execute('SELECT left_key,right_key FROM ignored_pairs'):
                if a in people and b in people:
                    pairs[(a, b)] = _pair(people, a, b, '已忽略', True)
        if 'source_candidates' in tables:
            for key, kind, site, account, original, digest, quality in db.execute(
                    'SELECT key,field,site,account,original,hash,quality FROM source_candidates'):
                row = people.get(key)
                if (not row or row.get('revision') or row.get('skip_banner') or kind not in ('image', 'banner')
                        or key in data.get('redirects', {}).values() or original != (row.get(kind) or '')):
                    continue
                tag = _token(key, kind, site, account, original, digest)
                if tag in hidden:
                    continue
                field = 'source-' + tag
                current = 'web.creator_banner' if kind == 'banner' else 'web.creator_portrait'
                suggestions[tag] = dict(id=tag, tag=tag, key=key, name=row['name'], kind=kind, value=site, page=0,
                                        book=None, digest=digest, quality=quality, can_apply=True,
                                        photo_url=url_for('web.creator_candidate', key=key, field=field),
                                        current_url=url_for(current, key=key) if original else None)
    return suggestions, pairs


def context(data, titles, tab, term, counts):
    from . import creator_merges
    people = {k: row for k, row in data['profiles'].items() if any(b in titles for b in row['books'])}
    path = state_path()
    hints, pairs = proposals(path, people, titles, data)
    health = overview(people, path, tab == 'overview')
    counts.update(overview=len(people), merge=sum(not p['ignored'] for p in pairs.values()), discovery=len(hints))
    result = dict(health=health, pairs=list(pairs.values()), suggestions=list(hints.values()))
    if tab == 'merge':
        owner = request.args.get('canonical')
        aliases = request.args.getlist('alias')
        selected = None
        if owner and aliases:
            selected = creator_merges.preview(data, owner, aliases)
            selected['people'] = [_author(people, k, titles) for k in [owner, *aliases]]
        authors = [k for k, row in people.items() if row['kind'] == '作者' and k != owner
                   and (not term or term == k or any(term in name for name in row['terms']))]
        authors.sort(key=lambda k: (k != term, people[k]['name']))
        groups = []
        for g in creator_merges.active(data):
            local = datetime.fromisoformat(g['created']).replace(tzinfo=timezone.utc).astimezone()
            groups.append(dict(g, name=people[g['canonical']]['name'], created=local.strftime('%Y-%m-%d %H:%M')))
        result.update(pinned=_author(people, owner, titles) if owner else None, merge_preview=selected,
                      authors=[_author(people, k, titles) for k in authors[:40]], active_merges=groups)
    return result


def source_photo(key, token):
    from .creator_review import require_admin
    require_admin()
    path = state_path()
    row = directory.profile(key)
    if not path or row.get('revision') or row.get('skip_banner') or key in directory.catalog().get('redirects', {}).values():
        abort(404)
    with read(path) as db:
        if 'source_candidates' not in _tables(db):
            abort(404)
        for kind, site, account, old, digest in db.execute(
                'SELECT field,site,account,original,hash FROM source_candidates WHERE key=?', (key,)):
            if old == (row.get(kind) or '') and token == _token(key, kind, site, account, old, digest):
                pic = db.execute('SELECT mime,image FROM source_photos WHERE hash=?', (digest,)).fetchone()
                if pic and hashlib.sha256(pic[1]).hexdigest() == digest:
                    return directory.image_response(pic)
    abort(404)


def _apply(item, people):
    if not item['can_apply']:
        abort(400)
    key, kind, value = item['key'], item['kind'], item['value']
    row = people[key]
    if kind in ('alias', 'rename'):
        aliases = row.get('editable_aliases', row['aliases'])
        if len(aliases) >= 80 or not value.strip() or len(value) > 120:
            abort(400)
        changes = dict(aliases=json.dumps([*aliases, value]))
    elif kind == 'account':
        from scripts.creator_discovery import _contacts
        if value not in set(_contacts(value)):
            abort(400)
        changes = dict(links=json.dumps([*row.get('extra_links', []), value]))
    else:
        pic = source_photo(key, item['id'])
        image = directory.prepare_image(pic.data, kind == 'banner', pic.mimetype)
        changes = (dict(banner=image, mode='native', book_id=None) if kind == 'banner'
                   else dict(face=image, decision='accepted', source=value))
    directory.save_edit(key, row.get('revision', ''), changes)


def submit(data, titles, tab, action):
    from . import creator_merges
    from scripts.creator_maintenance import ignore_pair
    form = request.form
    if tab == 'merge' and action == 'merge':
        creator_merges.merge(form.get('canonical'), form.getlist('alias'), form.get('version'),
                              confirmed=form.get('confirmed') == '1')
        message = '已合併作者，原始署名與人工設定均已保留。'
    elif tab == 'merge' and action == 'unmerge':
        creator_merges.undo(form.get('operation'))
        message = '已復原作者合併。'
    else:
        path = state_path()
        if not path:
            abort(409)
        people = {k: row for k, row in data['profiles'].items() if any(b in titles for b in row['books'])}
        hints, pairs = proposals(path, people, titles, data)
        if tab == 'merge' and action in ('ignore', 'unignore'):
            a, b = sorted((form.get('left', ''), form.get('right', '')))
            pair = pairs.get((a, b))
            if not pair or pair['ignored'] != (action == 'unignore'):
                abort(409)
            ignore_pair(path, a, b, action == 'ignore')
            message = '已忽略此組合。' if action == 'ignore' else '已解除忽略，重新探索時將再次比對。'
        elif tab == 'discovery' and action in ('apply', 'dismiss'):
            item = hints.get(form.get('id'))
            if not item:
                abort(409)
            if action == 'apply':
                _apply(item, people)
                message = '已採用建議，可從紀錄復原。'
            else:
                with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True)) as db, db:
                    db.execute('CREATE TABLE IF NOT EXISTS dismissed(id TEXT PRIMARY KEY)')
                    db.execute('INSERT OR IGNORE INTO dismissed VALUES (?)', (item['tag'],))
                message = '已略過此建議。'
        else:
            abort(400)
    flash(message, 'success')
    return redirect(url_for('web.creator_review', tab=tab), code=303)
