"""Optional local catalogue. Only serve profiles tied to visible books."""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import unicodedata
from contextlib import closing
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from flask import abort, flash, make_response, redirect, request, url_for
from flask_login import current_user
from PIL import Image, ImageOps
from . import calibre_db, cli_param, constants, db
from .render_template import render_title_template


_MONOGRAM_COLORS = (
    ('#102b39', '#91e9dc'), ('#372338', '#ffc6d2'), ('#3d3023', '#ffdaa0'),
    ('#232a49', '#bcd0ff'), ('#302345', '#e0ccff'), ('#1a3633', '#bcf1c2'),
)


def monogram(key, name, kind):
    """Derive decorative initials only at render time, never as a stored portrait."""
    name = unicodedata.normalize('NFKC', name)
    letters = re.sub(r'[\W_]', '', name)
    initials = re.match(r'[A-Za-z0-9]{2}', letters)
    if kind == '社團':
        shape = 'circle'
    elif kind in ('機構', '出版社') or re.search('公司|編集|編輯|出版社|委員[会會]|株式会社', name):
        shape = 'press'
    else:
        shape = 'person'
    seed = hashlib.sha256(key.encode('utf-8')).digest()
    background, color = _MONOGRAM_COLORS[seed[0] % len(_MONOGRAM_COLORS)]
    return dict(text=initials.group().upper() if initials else letters[:1] or '文',
                shape=shape, background=background, color=color, rotation=seed[1] % 8 * 45,
                angle=int.from_bytes(seed[2:4], 'big') % 360)


def fold(value):
    return ''.join(unicodedata.normalize('NFKC', value).casefold().split())


def allowed():
    return (current_user.is_authenticated and not current_user.is_anonymous
            and current_user.check_visibility(constants.SIDEBAR_AUTHOR))


def location():
    override = os.getenv('CALIBRE_WEB_CREATORS')
    if override:
        return Path(override).resolve()
    path = Path(cli_param.settings_path).resolve().with_name('creators.db')
    updated = path.with_name('creators.v2.db')
    return updated if updated.is_file() else path


def sidecar(name):
    path = location()
    if path.name == 'creators.v2.db':
        path = path.with_name('creators.db')
    return path.with_suffix('.' + name + '.db')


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
        stat = path.stat()
        version = (stat.st_dev, stat.st_ino, stat.st_mtime_ns)
        edits = sidecar('edits')
        if not edits.is_file():
            return snapshot(path, version)
        stat = edits.stat()
        if edits.with_name(edits.name + '-wal').exists():
            return edited_catalog.__wrapped__(path, version, edits, None)
        return edited_catalog(path, version, edits, (stat.st_ino, stat.st_mtime_ns))
    except (OSError, sqlite3.Error, KeyError, ValueError):
        return None


@lru_cache(maxsize=1)
def edited_catalog(path, version, edits, edit_version):
    data = snapshot(path, version)
    with closing(sqlite3.connect(edits.as_uri() + '?mode=ro', uri=True)) as cx:
        cx.execute('BEGIN')
        # Never mutate the cached snapshot. The small editorial overlay survives a new import.
        profiles = data['profiles'].copy()
        if cx.execute("SELECT 1 FROM sqlite_master WHERE name='edits'").fetchone():
            choices = {}
            backgrounds = {}
            history = set()
            links = {}
            if cx.execute("SELECT 1 FROM sqlite_master WHERE name='creator_links'").fetchone():
                links = dict(cx.execute('SELECT key,links FROM creator_links'))
            if cx.execute("SELECT 1 FROM sqlite_master WHERE name='edit_history'").fetchone():
                history = {k for k, in cx.execute('SELECT DISTINCT key FROM edit_history')}
            if cx.execute("SELECT 1 FROM sqlite_master WHERE name='backgrounds'").fetchone():
                backgrounds = dict(cx.execute('SELECT key, length(image) FROM backgrounds'))
            if cx.execute("SELECT 1 FROM sqlite_master WHERE name='banner_choices'").fetchone():
                choices = {k: dict(strategy=m, book_id=b, decision=d, source_label=s, can_undo=bool(u) or k in history)
                           for k, m, b, d, s, u in cx.execute(
                               'SELECT c.key, c.mode, c.book_id, c.decision, c.source, u.key '
                               'FROM banner_choices c LEFT JOIN creator_undo u ON c.key=u.key')}
            for key, aliases, face, banner, revision, position in cx.execute(
                    'SELECT key, aliases, length(face), length(banner), revision, rowid FROM edits'):
                if key not in profiles:
                    continue
                row = profiles[key] = dict(profiles[key], revision=revision, **choices.get(key, {}))
                if key in links:
                    row['extra_links'] = json.loads(links[key])
                    row['urls'] = [[link, '管理員確認'] for link in row['extra_links']] + row['urls']
                if key in backgrounds:
                    row['background'] = 'manual' if backgrounds[key] else 'hidden'
                if aliases is not None:
                    row['aliases'] = json.loads(aliases)
                    row['terms'] = terms(row)
                if face is not None:
                    row['image'] = 'manual' if face else ''
                    row['candidate'] = False
                    row['portrait_source'] = (row.get('source_label') or '管理員上傳') if face else ''
                    if not row.get('decision'):
                        row['decision'] = 'uploaded' if face else 'hidden'
                if banner is not None:
                    label = '已確認橫幅' if row.get('strategy') == 'native' else '管理員上傳'
                    row.update(banner='manual' if banner else '', badge=False, platform=label, banner_url='',
                               banner_override=True)
                    row['strategy'] = 'manual' if banner else 'none'
                row['edit_order'] = position
        from .creator_merges import overlay
        return overlay(cx, dict(data, profiles=profiles))


def _book_record(book):
    data = catalog()
    if not data:
        return None, None
    row = data['books'].get(str(book.id))
    if not row or row['uuid'] != book.uuid:
        return None, None
    return data, row


def book_credit_mode(book):
    """Limit a curated byline without hiding metadata on ordinary books."""
    _, row = _book_record(book)
    if not row or not row.get('single_credit'):
        return ''
    if any(a.name != 'Unknown' for a in book.ordered_authors):
        return 'author'
    return 'publisher' if book.publishers else 'blank'


def gallery(book):
    data, row = _book_record(book)
    if not row:
        return None
    if row.get('single_credit'):
        names = [a.name.replace('|', ',') for a in book.ordered_authors if a.name != 'Unknown']
        if names != [label for _, label in row['credits']]:
            return None  # The live byline changed after the last directory import.
    return [(key, label, data['profiles'][key]['image']) for key, label in row['credits']
            if label != 'Unknown']


def public_link(item):
    u = item[0]
    try:
        parsed = urlsplit(u)
        return (parsed.scheme in ('https', 'http') and parsed.hostname and parsed.username is None
                and '\\' not in u and not any(ord(ch) < 32 for ch in u))
    except ValueError:
        return False


def source_links(row):
    """Keep one direct profile per common platform, independent of review state."""
    order = ('Pixiv', 'FANBOX', 'X', 'Plurk', '台灣同人誌中心', '官網', 'Bangumi', 'Pixiv Sketch')
    chosen = {}
    other = {}
    seen = set()
    for name, url in row['primary']:
        if public_link([url]):
            chosen.setdefault(name, url)
            other.setdefault(url, '')
    for url, label in row['urls']:
        if not public_link([url]):
            continue
        parsed = urlsplit(url)
        host = parsed.hostname.removeprefix('www.')
        path = parsed.path.strip('/')
        name = None
        if host == 'pixiv.net':
            if path == 'member.php':
                path = 'users/' + parse_qs(parsed.query).get('id', [''])[0]
            if path.startswith('users/') and path[6:].isdigit():
                name, url = 'Pixiv', 'https://www.pixiv.net/' + path
        elif host in ('twitter.com', 'x.com') and path and '/' not in path and path not in ('home', 'search', 'intent'):
            name, url = 'X', 'https://x.com/' + path
        elif host.endswith('.fanbox.cc') and not path:
            name = 'FANBOX'
        elif host == 'plurk.com' and path and '/' not in path:
            name = 'Plurk'
        elif host == 'doujin.com.tw' and path.startswith(('authors/info/', 'groups/info/')):
            name = '台灣同人誌中心'
        elif host == 'sketch.pixiv.net' and path.startswith('@') and '/' not in path:
            name = 'Pixiv Sketch'
        if name and label not in ('歷史', '參考', '佐證'):
            chosen.setdefault(name, url)
        other.setdefault(url, label)

    def distinct(url):
        parsed = urlsplit(url)
        host = parsed.hostname.removeprefix('www.')
        if host in ('twitter.com', 'x.com'):
            identity = ('x.com', parsed.path.rstrip('/').casefold())
        else:
            identity = (host, parsed.path.rstrip('/'), parsed.query)
        if identity in seen:
            return False
        seen.add(identity)
        return True

    priority = sorted(chosen, key=lambda name: order.index(name) if name in order else len(order))
    primary = [(name, chosen[name]) for name in priority if distinct(chosen[name])]
    return primary, [(url, label) for url, label in other.items() if distinct(url)]


def work_metadata(ids, preview):
    """Only the visible slice. Never open archives in the directory request."""
    if not ids:
        return {}
    from . import config, language_badges
    from .library_progress import _page_counts
    counts = _page_counts(ids)
    langs = dict(language_badges._language_rows(ids))
    formats = calibre_db.session.query(db.Data.book, db.Data.format, db.Data.uncompressed_size).filter(
        db.Data.book.in_(ids)).order_by(db.Data.id)
    result = {}
    for bid, fmt, size in formats:
        if bid in result and fmt != 'CBZ':
            continue
        pages = counts.get(bid)
        samples = []
        if (preview and pages and fmt == 'CBZ' and current_user.role_viewer()
                and config.config_content_thumbs_enabled):
            samples = list(range(3, min(6, pages) + 1))
        language = langs.get(bid, '')
        codes = language_badges.language_codes([language])
        result[bid] = dict(lang={'zh': '中文', 'ja': '日文'}[codes[0]] if codes else language,
                           format=fmt, pages=pages, size=f'{size / 1000000:.1f} MB' if size else '', preview=samples)
    return result


def visible(data, keys=None, *, include_archived=False):
    filters = calibre_db.common_filters(True) if include_archived else calibre_db.common_filters()
    q = calibre_db.session.query(db.Books.id, db.Books.uuid, db.Books.title).filter(filters)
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


def smart_banner(data, key, row, titles, variant=None):
    mode = row.get('strategy', 'auto')
    if row.get('banner_override') or row.get('skip_banner') or (
            mode == 'auto' and row.get('banner') and not row.get('badge')):
        return None
    path = sidecar('banners')
    if not path.is_file():
        return None
    column = {None: 'mode', 'desktop': 'desktop', 'mobile': 'mobile'}[variant]
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as cx:
            pic = cx.execute('SELECT sources, ' + column + ' FROM banners WHERE key=? '
                             'AND requested_mode=? AND requested_book IS ?',
                             (key, mode, row.get('book_id'))).fetchone()
        if pic and all(int(b) in titles and int(b) in row['books'] and data['books'][b]['uuid'] == uuid
                       for b, uuid in json.loads(pic[0]).items()):
            return pic[1]
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
        return None


def backdrop(data, key, row, titles, variant=None):
    """Read the fingerprint or one image, rechecking every source on each request."""
    if not titles or row.get('skip_banner') or row.get('background') == 'hidden':
        return None
    manual = row.get('background') == 'manual'
    try:
        if manual or row.get('banner_override'):
            if not manual and not row.get('banner'):
                return None
            if not variant:
                return row['revision']
            sql = ('SELECT image FROM backgrounds WHERE key=?' if manual
                   else 'SELECT banner FROM edits WHERE key=?')
            with closing(sqlite3.connect(sidecar('edits').as_uri() + '?mode=ro', uri=True)) as cx:
                pic = cx.execute(sql, (key,)).fetchone()
            return ('image/jpeg', pic[0]) if pic else None
        mode = row.get('strategy', 'auto')
        path = sidecar('backdrops')
        if mode == 'collage' or not path.is_file():
            return None
        column = {None: 'fingerprint', 'desktop': 'desktop', 'tablet': 'tablet', 'mobile': 'mobile'}[variant]
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as cx:
            pic = cx.execute('SELECT sources, native, mode, ' + column + ' FROM backdrops '
                             'WHERE key=? AND requested_mode=? AND requested_book IS ?',
                             (key, mode, row.get('book_id'))).fetchone()
        if not pic:
            return None
        sources, native, origin, value = pic
        refs = json.loads(sources)
        if origin in ('spread', 'title'):
            from . import config
            if not current_user.role_viewer() or not config.config_content_thumbs_enabled:
                return None
        if origin == 'native' and (not native or native != row.get('banner')):
            return None
        if not refs and origin not in ('native', 'color'):
            return None
        if all(int(b) in titles and int(b) in row['books'] and data['books'][b]['uuid'] == uuid
               for b, uuid in refs.items()):
            return ('image/webp', value) if variant else value
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
        return None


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
        # Only redirect a retired author when their original credit belongs to the target.
        target = data['original'].get(chosen[1:]) if chosen.startswith('a') else None
        row = profiles.get(target)
        if (not row or row['kind'] != '作者' or chosen[1:] not in map(str, row.get('ids', ()))
                or not visible(data, row['books'])):
            abort(404)
        return redirect(url_for('web.creator_directory', who=target, q=term or None,
                                p=request.args.get('p', type=int),
                                density='list' if request.args.get('density') == 'list' else None))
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
    related, links, works, primary = [], [], [], []
    if focus:
        work_ids = ids(focus)
        if not work_ids:
            abort(404)
        background = backdrop(data, chosen, focus, titles)
        if background:
            focus = dict(focus, backdrop=background,
                         backdrop_manual=bool(focus.get('background') or focus.get('banner_override')))
        elif focus.get('background') == 'hidden':
            focus = dict(focus, banner='', badge=False)
        else:
            art = smart_banner(data, chosen, focus, titles)
            if art:
                focus = dict(focus, smart=True, platform='作品配色' if art == 'color' else '作品封面')
        for key in focus['related']:
            row = profiles[key]
            # The display count is limited to this author's visible works with this circle.
            overlap = set(work_ids).intersection(row['books'])
            if overlap:
                info = card(key, row)
                info['count'] = len(overlap)
                related.append(info)
        related.sort(key=lambda x: (-x['count'], x['name']))
        primary, links = source_links(focus)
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
                                   primary=primary, work_meta=work_metadata([w[0] for w in works[span]],
                                                                           total == 1 and not compact),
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
    data = catalog()
    if not data:
        abort(404)
    key = data.get('redirects', {}).get(key, key)
    row = data['profiles'].get(key)
    if not row:
        abort(404)
    titles = visible(data, row['books'])
    if not titles:
        abort(404)
    if banner and request and 'variant' in request.args:
        variant = request.args['variant']
        if variant in ('background-desktop', 'background-tablet', 'background-mobile'):
            return image_response(backdrop(data, key, row, titles, variant[11:]))
        if variant not in ('desktop', 'mobile'):
            abort(404)
        return image_response(('image/webp', smart_banner(data, key, row, titles, variant)))
    ref = row.get('banner' if banner else 'image')
    if not ref:
        abort(404)
    path = location()
    if ref == 'manual':
        path = sidecar('edits')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as cx:
        if ref == 'manual':
            column = 'banner' if banner else 'face'
            pic = cx.execute("SELECT 'image/jpeg', " + column + " FROM edits WHERE key=?", (key,)).fetchone()
        else:
            pic = cx.execute('SELECT mime, image FROM photos WHERE hash=?', (ref,)).fetchone()
    return image_response(pic)


def image_response(pic):
    if not pic or not pic[1] or pic[0] not in ('image/png', 'image/jpeg', 'image/webp', 'image/avif', 'image/gif'):
        abort(404)
    result = make_response(pic[1])
    result.headers.update({'Content-Type': pic[0], 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-cache'})
    result.set_etag(hashlib.sha256(pic[1]).hexdigest())
    return result.make_conditional(request)


def upload(file, banner):
    limit = 5 * 1024 * 1024
    raw = file.stream.read(limit + 1)
    if len(raw) > limit:
        abort(413)
    return prepare_image(raw, banner)


def prepare_image(raw, banner, imported_mime=None):
    formats = ['JPEG', 'PNG', 'WEBP']
    if imported_mime == 'image/gif':
        formats.append('GIF')
    elif imported_mime == 'image/avif':
        if 'AVIF' not in Image.OPEN:
            import pillow_avif  # noqa: F401 - registers the decoder on Pillow 10
        formats.append('AVIF')
    try:
        with Image.open(BytesIO(raw), formats=formats) as image:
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


def save_edit(key, revision, changes, *, undo=False):
    return save_edits([(key, revision, changes, undo)])[0]


def save_edits(entries):
    # Store the reviewed image itself. A later snapshot may retire or replace that candidate.
    path = sidecar('edits')
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(path)) as cx, cx:
        cx.execute('BEGIN IMMEDIATE')
        cx.execute('CREATE TABLE IF NOT EXISTS edits(key TEXT PRIMARY KEY, aliases TEXT, '
                   'face BLOB, banner BLOB, revision TEXT NOT NULL)')
        cx.execute('CREATE TABLE IF NOT EXISTS banner_choices(key TEXT PRIMARY KEY, mode TEXT, '
                   'book_id INTEGER, decision TEXT, source TEXT)')
        cx.execute('CREATE TABLE IF NOT EXISTS creator_undo(key TEXT PRIMARY KEY, face BLOB, banner BLOB, '
                   'mode TEXT, book_id INTEGER, decision TEXT, source TEXT)')
        cx.execute('CREATE TABLE IF NOT EXISTS edit_history(id INTEGER PRIMARY KEY, key TEXT NOT NULL, '
                   'operation TEXT NOT NULL, field TEXT NOT NULL, value BLOB, created TEXT DEFAULT CURRENT_TIMESTAMP)')
        cx.execute('CREATE INDEX IF NOT EXISTS edit_history_key ON edit_history(key,id)')
        cx.execute('CREATE TABLE IF NOT EXISTS backgrounds(key TEXT PRIMARY KEY, image BLOB NOT NULL)')
        cx.execute('CREATE TABLE IF NOT EXISTS creator_links(key TEXT PRIMARY KEY, links TEXT NOT NULL)')
        merged = cx.execute("SELECT 1 FROM sqlite_master WHERE name='creator_merges'").fetchone()
        tokens = []
        for key, revision, changes, undo in entries:
            if merged and cx.execute('SELECT 1 FROM creator_merges WHERE alias=?', (key,)).fetchone():
                abort(409, '作者已合併，請重新載入。')
            tokens.append(_edit_record(cx, key, revision, changes, undo))
    edited_catalog.cache_clear()
    return tokens


def _edit_record(cx, key, revision, changes, undo):
    old = cx.execute('SELECT revision, aliases, face, banner, mode, book_id, decision, source FROM edits '
                     'LEFT JOIN banner_choices USING(key) WHERE key=?', (key,)).fetchone()
    if revision != (old[0] if old else ''):
        abort(409, '資料已更新，請重新載入後再編輯。')
    fields = ('face', 'banner', 'mode', 'book_id', 'decision', 'source')
    values = dict(zip(fields, old[2:] if old else ()), aliases=old[1] if old else None)
    token = secrets.token_hex(16)
    if undo:
        last = cx.execute('SELECT operation FROM edit_history WHERE key=? ORDER BY id DESC LIMIT 1',
                          (key,)).fetchone()
        if last:
            changes = dict(cx.execute('SELECT field,value FROM edit_history WHERE key=? AND operation=?',
                                      (key, last[0])))
            cx.execute('DELETE FROM edit_history WHERE key=? AND operation=?', (key, last[0]))
        else:
            # Keep the pre-upgrade undo slot beneath any new edits.
            previous = cx.execute('SELECT face, banner, mode, book_id, decision, source FROM creator_undo '
                                  'WHERE key=?', (key,)).fetchone()
            if not previous:
                abort(409)
            changes = dict(zip(fields, previous))
            cx.execute('DELETE FROM creator_undo WHERE key=?', (key,))
    else:
        # Save only changed fields. Editing a name must not duplicate the image blobs.
        if 'links' in changes:
            links = cx.execute('SELECT links FROM creator_links WHERE key=?', (key,)).fetchone()
            values['links'] = links[0] if links else None
        if 'background' in changes:
            image = cx.execute('SELECT image FROM backgrounds WHERE key=?', (key,)).fetchone()
            values['background'] = image[0] if image else None
        cx.executemany('INSERT INTO edit_history(key,operation,field,value) VALUES(?,?,?,?)',
                       ((key, token, f, values.get(f)) for f in changes if changes[f] != values.get(f)))
    values.update(changes)
    if 'links' in changes:
        if changes['links'] is None:
            cx.execute('DELETE FROM creator_links WHERE key=?', (key,))
        else:
            cx.execute('INSERT OR REPLACE INTO creator_links VALUES (?,?)', (key, changes['links']))
    if 'background' in changes:
        if changes['background'] is None:
            cx.execute('DELETE FROM backgrounds WHERE key=?', (key,))
        else:
            cx.execute('INSERT OR REPLACE INTO backgrounds VALUES (?,?)', (key, changes['background']))
    cx.execute('INSERT OR REPLACE INTO banner_choices VALUES (?,?,?,?,?)',
               (key, values.get('mode') or 'auto', values.get('book_id'), values.get('decision'), values.get('source')))
    cx.execute('INSERT OR REPLACE INTO edits VALUES (?,?,?,?,?)',
               (key, values['aliases'], values.get('face'), values.get('banner'), token))
    return token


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
        saved = row.get('editable_aliases', row['aliases'])
        if names != saved and aliases != saved:
            changes['aliases'] = json.dumps(aliases)
    for field in ('face', 'banner', 'background'):
        mode = request.form.get(field + '_mode', 'keep')
        file = request.files.get(field)
        if row.get('skip_banner') and field != 'face' and (file or mode != 'keep'):
            abort(400)
        if file and mode == 'keep':
            changes[field] = upload(file, field != 'face')
        elif not file and mode in ('reset', 'hide'):
            changes[field] = None if mode == 'reset' else b''
        elif file or mode != 'keep':
            abort(400)

    if changes:
        if 'face' in changes:
            changes.update(decision=None, source=None)
        if 'banner' in changes:
            changes.update(mode='auto', book_id=None)
        save_edit(key, request.form.get('revision'), changes)
        flash('已更新作者與社團資料。', 'success')
    return redirect(url_for('web.creator_review', tab='banners', who=key), code=303)
