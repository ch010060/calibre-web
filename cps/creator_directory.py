"""Optional local catalogue. Only serve profiles tied to visible books."""
import hashlib
import json
import os
import secrets
import sqlite3
import unicodedata
from contextlib import closing
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from flask import abort, flash, make_response, redirect, request, url_for
from flask_login import current_user
from PIL import Image, ImageOps
from . import calibre_db, cli_param, constants, db
from .render_template import render_title_template


def fold(value):
    return ''.join(unicodedata.normalize('NFKC', value).casefold().split())


def allowed():
    return (current_user.is_authenticated and not current_user.is_anonymous
            and current_user.check_visibility(constants.SIDEBAR_AUTHOR))


def location():
    override = os.getenv('CALIBRE_WEB_CREATORS')
    return Path(override).resolve() if override else Path(cli_param.settings_path).resolve().with_name('creators.db')


def terms(row):
    return {fold(s) for name in ('aliases', 'spell', 'previous') for s in row.get(name, [])} | {fold(row['name'])}


@lru_cache(maxsize=1)
def snapshot(path, revision):
    with closing(sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True)) as cx:
        if cx.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('Unknown creator snapshot format')
        rows = {key: json.loads(data) for key, data in cx.execute('SELECT key, value FROM directory')}
    for x in rows['profiles'].values():
        x['terms'] = terms(x)
    return rows


def catalog():
    if not allowed():
        return None
    path = location()
    try:
        data = snapshot(path, path.stat().st_mtime_ns)
        edits = path.with_suffix('.edits.db')
        if not edits.is_file():
            return data
        # Never mutate the cached snapshot. The small editorial overlay survives a new import.
        profiles = data['profiles'].copy()
        with closing(sqlite3.connect(edits.as_uri() + '?mode=ro', uri=True)) as cx:
            for key, aliases, face, banner, revision in cx.execute(
                    'SELECT key, aliases, length(face), length(banner), revision FROM edits'):
                if key not in profiles:
                    continue
                row = profiles[key] = dict(profiles[key], revision=revision)
                if aliases is not None:
                    row['aliases'] = json.loads(aliases)
                    row['terms'] = terms(row)
                if face is not None:
                    row['image'] = 'manual' if face else ''
                    row['candidate'] = False
                    row['portrait_source'] = '管理員上傳' if face else ''
                if banner is not None:
                    row.update(banner='manual' if banner else '', badge=False, platform='管理員上傳', banner_url='')
        return dict(data, profiles=profiles)
    except (OSError, sqlite3.Error, KeyError, ValueError):
        return None


def gallery(book):
    data = catalog()
    if not data:
        return None
    row = data['books'].get(str(book.id))
    if not row or row['uuid'] != book.uuid:
        return None
    return [(key, label, data['profiles'][key]['image']) for key, label in row['credits']]


def public_link(item):
    u = item[0]
    try:
        parsed = urlsplit(u)
        return (parsed.scheme in ('https', 'http') and parsed.hostname and parsed.username is None
                and '\\' not in u and not any(ord(ch) < 32 for ch in u))
    except ValueError:
        return False


def visible(data, keys=None):
    q = calibre_db.session.query(db.Books.id, db.Books.uuid, db.Books.title).filter(calibre_db.common_filters())
    scope = set(keys) if keys is not None else None
    if scope is not None and len(scope) <= 800:
        q = q.filter(db.Books.id.in_(scope))
    return {b: title for b, uuid, title in q if (scope is None or b in scope)
            and data['books'].get(str(b), {}).get('uuid') == uuid}


def matches(term):
    """Offer exact aliases separately, leaving the ranked book stream and paging intact."""
    data = catalog()
    if not data:
        return []
    query = fold(term)
    found = [(k, x) for k, x in data['profiles'].items() if query in x['terms']]
    if not found:
        return []
    titles = visible(data, {b for _, x in found for b in x['books']})
    return [(k, x['name']) for k, x in found if any(b in titles for b in x['books'])]


def response():
    data = catalog()
    if not data:
        abort(404)
    profiles = data['profiles']
    chosen = request.args.get('who', '')
    if not chosen and request.args.get('original'):
        chosen = data['original'].get(request.args['original'])
        if not chosen:
            abort(404)
    term = request.args.get('q', '').strip()[:120]
    query = fold(term)
    role = ''
    for prefix in ('作者:', '社團:'):
        if query.startswith(prefix):
            role, query = prefix[:-1], query[len(prefix):]
    if chosen and chosen not in profiles:
        abort(404)
    focus = profiles.get(chosen)
    results = [(k, r) for k, r in profiles.items()
               if not chosen and (not role or role == r['kind']) and any(query in s for s in r['terms'])]
    titles = visible(data, focus['books'] if focus else None)

    def ids(row):
        return [b for b in row['books'] if b in titles]

    def card(key, row):
        return dict(key=key, name=row['name'], kind=row['kind'], image=row['image'], candidate=row.get('candidate'),
                    aliases=row['aliases'], previous=row.get('previous', []), count=len(ids(row)))

    items = [card(k, r) for k, r in results if any(i in titles for i in r['books'])]
    items.sort(key=lambda x: (query not in profiles[x['key']]['terms'], -x['count'], x['name']))
    related, links, works = [], [], []
    if focus:
        work_ids = ids(focus)
        if not work_ids:
            abort(404)
        for key in focus['related']:
            row = profiles[key]
            # The display count is limited to this author's visible works with this circle.
            overlap = set(work_ids).intersection(row['books'])
            if overlap:
                info = card(key, row)
                info['count'] = len(overlap)
                related.append(info)
        related.sort(key=lambda x: (-x['count'], x['name']))
        links = [link for link in focus['urls'] if public_link(link)]
        links.sort(key=lambda item: item[1] in ('候選', '歷史', '參考', '佐證'))
        works = [(b, titles[b], data['books'][str(b)]['credits']) for b in work_ids]
    compact = request.args.get('density') == 'list'
    total = len(works or items)
    size = 48 if not focus else 36
    page = min(max(1, request.args.get('p', 1, type=int)), max(1, (total + size - 1) // size))
    span = slice((page - 1) * size, page * size)

    def href(who='', q='', p=1, dense=compact):
        return url_for('web.creator_directory', who=who or None, q=q or None, p=p if p > 1 else None,
                       density='list' if dense else None)

    result = render_title_template('creator_directory.html', page='creators', query_text=term,
                                   title=focus['name'] if focus else '作者與社團', focus=focus, key=chosen,
                                   items=items[span], works=works[span], related=related, sources=links,
                                   primary=[(name, u) for name, u in focus['primary'] if public_link([u])] if focus else [],
                                   can_edit=current_user.role_admin(), compact=compact, href=href, number=page,
                                   total=total, next_page=total > page * size)
    result = make_response(result)
    result.headers['Cache-Control'] = 'private, no-store'
    return result


def profile(key):
    data = catalog()
    row = data and data['profiles'].get(key)
    if not row or not visible(data, row['books']):
        abort(404)
    return row


def portrait(key, banner=False):
    ref = profile(key).get('banner' if banner else 'image')
    if not ref:
        abort(404)
    path = location()
    if ref == 'manual':
        path = path.with_suffix('.edits.db')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as cx:
        if ref == 'manual':
            column = 'banner' if banner else 'face'
            pic = cx.execute("SELECT 'image/jpeg', " + column + " FROM edits WHERE key=?", (key,)).fetchone()
        else:
            pic = cx.execute('SELECT mime, image FROM photos WHERE hash=?', (ref,)).fetchone()
    if not pic or not pic[1] or pic[0] not in ('image/png', 'image/jpeg', 'image/webp', 'image/avif', 'image/gif'):
        abort(404)
    result = make_response(pic[1])
    result.headers.update({'Content-Type': pic[0], 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-cache'})
    result.set_etag(hashlib.sha256(pic[1]).hexdigest() if ref == 'manual' else ref)
    return result.make_conditional(request)


def upload(file, banner):
    limit = 5 * 1024 * 1024
    raw = file.stream.read(limit + 1)
    if len(raw) > limit:
        abort(413)
    try:
        with Image.open(BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP']) as image:
            if image.width * image.height > 16000000:
                abort(413)
            image = ImageOps.exif_transpose(image).convert('RGB')
            if banner:
                image.thumbnail((1800, 800))
            else:
                image = ImageOps.fit(image, (384, 384))
            output = BytesIO()
            image.save(output, 'JPEG', quality=90)
            return output.getvalue()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        abort(400, '圖片無法讀取，請使用 JPEG、PNG 或 WebP。')


def edit(key):
    if not allowed() or not current_user.role_admin():
        abort(403)
    row = profile(key)
    changes = {}
    if request.form.get('reset_aliases'):
        changes['aliases'] = None
    elif 'aliases' in request.form:
        names = request.form['aliases'].splitlines()
        aliases, seen = [], {fold(row['name'])}
        for name in names:
            term = fold(name)
            if term and term not in seen:
                seen.add(term)
                aliases.append(name.strip())
        if len(aliases) > 80 or any(len(s) > 120 for s in aliases):
            abort(400)
        if aliases != row['aliases']:
            changes['aliases'] = json.dumps(aliases)
    for field in ('face', 'banner'):
        mode = request.form.get(field + '_mode', 'keep')
        file = request.files.get(field)
        if file and mode == 'keep':
            changes[field] = upload(file, field == 'banner')
        elif not file and mode in ('reset', 'hide'):
            changes[field] = None if mode == 'reset' else b''
        elif file or mode != 'keep':
            abort(400)

    if changes:
        with closing(sqlite3.connect(location().with_suffix('.edits.db'))) as cx, cx:
            cx.execute('CREATE TABLE IF NOT EXISTS edits(key TEXT PRIMARY KEY, aliases TEXT, '
                       'face BLOB, banner BLOB, revision TEXT NOT NULL)')
            cx.execute('BEGIN IMMEDIATE')
            current = cx.execute('SELECT aliases, face, banner, revision FROM edits WHERE key=?', (key,)).fetchone()
            if request.form.get('revision') != (current[3] if current else ''):
                abort(409, '資料已更新，請重新載入後再編輯。')
            values = dict(zip(('aliases', 'face', 'banner'), current or ()))
            values.update(changes)
            cx.execute('INSERT OR REPLACE INTO edits VALUES (?,?,?,?,?)',
                       (key, values.get('aliases'), values.get('face'), values.get('banner'), secrets.token_hex(16)))
        flash('已更新作者與社團資料。', 'success')
    return redirect(url_for('web.creator_directory', who=key,
                            density='list' if request.form.get('density') == 'list' else None), code=303)
