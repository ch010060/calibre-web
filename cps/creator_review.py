"""Admin-only review of imported candidates and locally generated artwork."""
import hashlib
import json
import sqlite3
from contextlib import closing

from flask import abort, flash, make_response, redirect, request, url_for

from . import creator_directory as directory
from . import creator_console as console

PENDING = ('suspect', 'suggested', 'pending')


def require_admin():
    if not directory.allowed() or not directory.current_user.role_admin():
        abort(403)


def candidate(key, field):
    require_admin()
    if field.startswith('source-'):
        return console.source_photo(key, field[7:])
    row = directory.profile(key)
    if row.get('skip_banner') or field not in ('face', 'alternative', 'banner'):
        abort(404)
    ref = row.get('review', {}).get(field)
    if not ref:
        abort(404)
    with closing(sqlite3.connect(directory.location().as_uri() + '?mode=ro', uri=True)) as cx:
        return directory.image_response(cx.execute('SELECT mime, image FROM photos WHERE hash=?', (ref,)).fetchone())


def revision(key, row):
    # Bind the form to the exact candidate as well as the last manual edit.
    version = [key, row.get('revision'), row.get('review'), row.get('image'), row.get('banner')]
    return hashlib.sha256(json.dumps(version, sort_keys=True).encode()).hexdigest()


def status(row):
    if row.get('decision'):
        return row['decision']
    return row.get('review', {}).get('status', 'accepted' if row.get('image') else 'missing')


def listing():
    require_admin()
    data = directory.catalog()
    if not data:
        abort(404)
    titles = directory.visible(data)
    tabs = dict(portraits=[], missing=[], banners=[], history=[], overview=[], merge=[], discovery=[])
    tab = request.args.get('tab', 'portraits')
    if tab not in tabs:
        abort(400)
    q = request.args.get('q', '').strip()[:120]
    source = request.args.get('source', '')[:120]
    term = directory.fold(q)
    for key, row in data['profiles'].items():
        if not any(b in titles for b in row['books']):
            continue
        if term and term != key and not any(term in t for t in row['terms']):
            continue
        check = row.get('review', {})
        state = status(row)
        label = (check.get('banner_source') or row.get('platform')) if tab == 'banners' else (
            row.get('source_label') or row.get('portrait_source') or check.get('source'))
        item = dict(key=key, name=row['name'], kind=row['kind'], aliases=row['aliases'], status=state,
                    editable_aliases=row.get('editable_aliases', row['aliases']),
                    can_undo=row.get('can_undo', False), source=label or '', strategy=row.get('strategy', 'auto'),
                    book_id=row.get('book_id'), order=row.get('edit_order', 0))
        tabs['banners'].append(item)
        if row.get('skip_banner'):
            item.update(skip_banner=True, strategy='none')
            continue
        if state in PENDING:
            tabs['portraits'].append(item)
        elif state == 'missing' and row['kind'] == '作者':
            tabs['missing'].append(item)
        if item['can_undo'] or row.get('decision') or row.get('banner_override') or state == 'uploaded':
            tabs['history'].append(item)
    tabs['portraits'].sort(key=lambda i: (PENDING.index(i['status']), i['name']))
    tabs['history'].sort(key=lambda i: -i['order'])
    tabs['banners'].sort(key=lambda i: (not data['profiles'][i['key']].get('review', {}).get('banner'), i['name']))
    sources = sorted({i['source'] for i in tabs[tab] if i['source']})
    items = [i for i in tabs[tab] if not source or source == i['source']]
    return data, titles, items, dict(tab=tab, q=q, source=source, sources=sources,
                                     counts={k: len(items if k == tab else v) for k, v in tabs.items()},
                                     density='list' if request.args.get('density') == 'list' else '')


def queue():
    data, titles, items, context = listing()
    context.update(console.context(data, titles, context['tab'], directory.fold(context['q']), context['counts']))
    who = request.args.get('who')
    size = 24
    pages = max(1, (len(items) + size - 1) // size)
    number = min(pages, max(1, request.args.get('page', 1, type=int)))
    number = next((n // size + 1 for n, i in enumerate(items) if i['key'] == who), number)
    items = items[(number - 1) * size:number * size]
    selected = next((i for i in items if i['key'] == who), items[0] if items else None)
    for item in items:
        key = item['key']
        row = data['profiles'][key]
        check = row.get('review', {})
        books = [b for b in row['books'] if b in titles]
        choices = row.get('editable_books') if context['tab'] == 'banners' else None
        item.update(count=len(books), revision=revision(key, row), note=check.get('note', ''), face_url=None,
                    native_note=check.get('banner_note', ''), alternative_source=check.get('alternative_source', ''),
                    native_source=check.get('banner_source', ''), banner_url=None, books=[])
        for name, field in [('url', 'url'), ('native_link', 'banner_url'), ('alternative_link', 'alternative_url')]:
            link = check.get(field)
            item[name] = link if link and directory.public_link([link]) else None
        if row.get('decision'):
            if row['decision'] != 'accepted':
                item['url'] = None
            elif row.get('source_label') and row.get('source_label') == check.get('alternative_source'):
                item['url'] = item['alternative_link']
            item['note'] = ''
        if row.get('image'):
            item['face_url'] = url_for('web.creator_portrait', key=key)
        if item['status'] == 'suspect':
            item['face_url'] = url_for('web.creator_candidate', key=key, field='face')
        for field, name in [('alternative', 'alternative_url'), ('banner', 'native_url')]:
            item[name] = url_for('web.creator_candidate', key=key, field=field) if check.get(field) else None
        item['batchable'] = _batchable(row)
        if item is selected or context['tab'] != 'banners':
            item['books'] = [dict(id=b, title=titles[b], cover=url_for('web.get_cover', book_id=b, resolution='sm'))
                             for b in (books if item is selected else books[:3]) if choices is None or b in choices]
        if item is selected and context['tab'] == 'banners':
            version = directory.backdrop(data, key, row, titles)
            item.update(edit_revision=row.get('revision', ''), background=row.get('background'),
                        background_url=url_for('web.creator_banner', key=key, variant='background-desktop',
                                               v=version) if version else None)
            if directory.smart_banner(data, key, row, titles):
                item['banner_url'] = url_for('web.creator_banner', key=key, variant='desktop')
            elif row.get('banner'):
                item['banner_url'] = url_for('web.creator_banner', key=key)
    undo = None
    last = request.args.get('undo', '')
    row = data['profiles'].get(last)
    if (row and row.get('can_undo') and row.get('revision') == request.args.get('version')
            and any(b in titles for b in row['books'])):
        undo = dict(key=last, name=row['name'], revision=revision(last, row))
    result = make_response(directory.render_title_template(
        'creator_review.html', page='creators', title='作者頭像與橫幅審核', items=items,
        selected=selected, undo=undo, number=number, pages=pages, **context))
    result.headers['Cache-Control'] = 'private, no-store'
    return result


def _batchable(row):
    return (status(row) in ('pending', 'suggested') and bool(row.get('image')) and not row.get('revision')
            and not row.get('skip_banner') and row.get('review', {}).get('face') == row['image'])


def _batch(data, items, context):
    keys = request.form.getlist('key')
    if context['tab'] != 'portraits' or not 1 <= len(keys) <= 24 or len(set(keys)) != len(keys):
        abort(400)
    valid = {item['key'] for item in items}
    entries = []
    for key in keys:
        row = data['profiles'].get(key)
        if key not in valid or not _batchable(row) or request.form.get('revision_' + key) != revision(key, row):
            abort(409, '待審清單已更新，整批未套用。')
        pic = candidate(key, 'face')
        changes = dict(face=directory.prepare_image(pic.data, False, pic.mimetype), decision='accepted',
                       source=row['review'].get('source') or '已確認')
        entries.append((key, row.get('revision', ''), changes, False))
    directory.save_edits(entries)
    flash(f'已確認 {len(keys)} 筆頭像，可從紀錄逐筆復原。', 'success')
    return redirect(url_for('web.creator_review', **{k: context[k] or None for k in ('tab','density','q','source')}),
                    code=303)


def submit():
    data, titles, items, context = listing()
    key = request.form.get('key', '')
    action = request.form.get('action')
    if context['tab'] in ('merge', 'discovery'):
        return console.submit(data, titles, context['tab'], action)
    if action == 'batch':
        return _batch(data, items, context)
    row = data['profiles'].get(key)
    if not row or row.get('skip_banner') or not any(b in titles for b in row['books']):
        abort(404)
    if request.form.get('revision') != revision(key, row):
        abort(409, '圖片或審核結果已更新，請重新載入。')
    check = row.get('review', {})
    position = next((n for n, i in enumerate(items) if i['key'] == key), None)
    if action != 'undo' and position is None:
        abort(400)
    args = {k: context[k] or None for k in ('q', 'source', 'density', 'tab')}
    if action in ('accept', 'reject', 'skip', 'replace') and items:
        args['who'] = items[(position + 1) % len(items)]['key']
    else:
        args['who'] = key
    if action == 'skip':
        return redirect(url_for('web.creator_review', **args), code=303)
    if action in ('rediscover', 'regenerate'):
        from scripts.creator_maintenance import enqueue
        path = console.state_path()
        if not path:
            abort(409)
        books = {b: data['books'][str(b)]['uuid'] for b in row['books'] if b in titles}
        enqueue(path, key, books if action == 'rediscover' else None)
        flash('已排入每日維護，人工設定將保留。', 'success')
        return redirect(url_for('web.creator_review', **args), code=303)

    def reviewed(field):
        pic = candidate(key, field)
        return directory.prepare_image(pic.data, field == 'banner', pic.mimetype)

    if action == 'accept' and status(row) in ('pending', 'suggested') and check.get('face') == row.get('image'):
        changes = dict(face=reviewed('face'), decision='accepted', source=check.get('source') or '已確認')
    elif action == 'reject' and status(row) in PENDING:
        changes = dict(face=b'', decision='rejected', source=None)
    elif action == 'replace':
        file = request.files.get('face')
        if file:
            changes = dict(face=directory.upload(file, False), decision='uploaded', source='管理員上傳')
        elif check.get('alternative'):
            changes = dict(face=reviewed('alternative'), decision='accepted', source=check.get('alternative_source'))
        else:
            abort(400)
    elif action == 'banner' and context['tab'] == 'banners':
        mode = request.form.get('strategy')
        book = request.form.get('book_id')
        if mode == 'manual' and row.get('strategy') == 'manual':
            return redirect(url_for('web.creator_review', **args), code=303)
        if mode not in ('auto', 'single', 'collage', 'color', 'native', 'none'):
            abort(400)
        book_id = request.form.get('book_id', type=int) if book and mode not in ('native', 'none') else None
        if book and mode not in ('native', 'none') and (
                book_id not in titles or book_id not in row.get('editable_books', row['books'])):
            abort(400)
        if mode == row.get('strategy', 'auto') and book_id == row.get('book_id'):
            return redirect(url_for('web.creator_review', **args), code=303)
        image = reviewed('banner') if mode == 'native' else b'' if mode == 'none' else None
        changes = dict(banner=image, mode=mode, book_id=book_id)
    elif action == 'undo' and row.get('can_undo'):
        changes = {}
    else:
        abort(400)
    token = directory.save_edit(key, row.get('revision', ''), changes, undo=action == 'undo')
    if action != 'undo':
        args['undo'] = key
        args['version'] = token
    flash('已復原。' if action == 'undo' else '已儲存審核結果。', 'success')
    return redirect(url_for('web.creator_review', **args), code=303)
