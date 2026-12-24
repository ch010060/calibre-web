"""Cross-book views for a viewer's saved comic pages."""
import hashlib
from collections import defaultdict
from datetime import datetime

from flask import abort, current_app, jsonify, make_response, request, url_for
from flask_login import current_user
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from . import calibre_db, db, page_favorites, ub
from .library_progress import comic_bookmark_filter


def _owned():
    if current_user.is_anonymous:
        abort(403)
    return ub.session.query(ub.PageFavorite).filter_by(user_id=current_user.id)


def _books(ids, details=False):
    keys = list(set(ids))
    if not keys:
        return {}
    if details:
        query = calibre_db.session.query(db.Books).options(
            selectinload(db.Books.authors), selectinload(db.Books.data))
    else:
        query = calibre_db.session.query(db.Books.id, db.Books.uuid)
    query = query.filter(calibre_db.common_filters())
    return {(book.id, book.uuid): book for offset in range(0, len(keys), 800)
            for book in query.filter(db.Books.id.in_(keys[offset:offset + 800]))}


def visible_counts():
    model = ub.PageFavorite
    counts = {(book, uuid): total for book, uuid, total in
              _owned().with_entities(model.book_id, model.book_uuid, func.count(model.id))
              .group_by(model.book_id, model.book_uuid)}
    return sum(counts.get(key, 0) for key in _books(k[0] for k in counts))


def _resume_links(formats):
    """One lookup per batch, keyed by the same account, book and format as read_book."""
    model = ub.Bookmark
    query = ub.session.query(model.book_id, model.format, model.bookmark_key).filter(
        comic_bookmark_filter(current_user.id)).order_by(model.id)
    keys = list({key for key, fmt in formats})
    links = {}
    for offset in range(0, len(keys), 800):
        for key, fmt, position in query.filter(model.book_id.in_(keys[offset:offset + 800])):
            fmt = fmt.lower()
            if (key, fmt) in formats:
                links[f"{key}:{fmt}"] = dict(page=int(position) + 1, url=url_for(
                    'web.read_book', book_id=key, book_format=fmt, source='favorites'))
    return links


def gallery_payload():
    model = ub.PageFavorite
    rows = _owned().order_by(model.created_at.desc(), model.id.desc()).all()
    books = _books((row.book_id for row in rows), details=True)
    groups = defaultdict(list)
    for row in rows:
        if (row.book_id, row.book_uuid) in books:
            groups[row.book_id, row.book_uuid, row.format].append(row)
    pages = {}
    for (key, uuid, fmt), group in groups.items():
        pages.update(page_favorites.resolve(books[key, uuid], fmt, group))
    items = []
    formats = set()
    for row in rows:
        book = books.get((row.book_id, row.book_uuid))
        if book is None:
            continue
        number = pages[row.id]
        if number:
            formats.add((book.id, row.format))
        items.append(dict(
            id=row.id, book=book.id, format=row.format, page=number or row.page, wide=row.wide, title=book.title,
            author=', '.join(a.name.replace('|', ',') for a in book.authors),
            cover=url_for('web.get_cover', book_id=book.id),
            gallery=url_for('web.show_book', book_id=book.id),
            thumb=url_for('web.favorite_thumb', favorite_id=row.id) if number else None,
            original=url_for('web.favorite_original', favorite_id=row.id) if number else None,
            reader=url_for('web.read_book', book_id=book.id, book_format=row.format,
                           favorite=row.id, source='favorites') if number else None,
            unresolved=not number))
    return dict(items=items, resume=_resume_links(formats),
                remove=url_for('web.remove_favorite_page'), undo=url_for('web.undo_favorite_page'))


def _book(key, uuid):
    book = calibre_db.get_filtered_book(key)
    if not book or book.uuid != uuid:
        abort(404)
    return book


def _resize(raw, ext):
    from . import web
    with web.render_slots:
        return web._resize_content(raw, 160, ext)


def media(favorite_id, original=False):
    from . import web

    if not 0 < favorite_id < 2**63 or (not original and not web.config.config_content_thumbs_enabled):
        abort(404)
    row = _owned().filter_by(id=favorite_id).first()
    if not row:
        abort(404)
    book = _book(row.book_id, row.book_uuid)
    fmt = row.format
    version = page_favorites.revision(book, fmt)
    page = page_favorites.resolve(book, fmt, [row])[row.id]
    if not page:
        abort(404)
    # Legacy thumbnails have no format or source digest. Only reuse previews
    # rendered from a verified member, even when the preferred format changes.
    key = ('favorite', row.digest, 160)
    cached = None if original else web.cached_preview(key)
    if cached:
        data, mime = cached
    else:
        try:
            names, extract = web._open_comic_archive(book, fmt)
            raw = extract(page - 1) if names[page - 1] == row.name else None
            if not raw or hashlib.sha256(raw).hexdigest() != row.digest:
                abort(404)
            ext = row.name.rpartition('.')[-1].lower()
            if original:
                data, mime = raw, web.PAGE_MIMETYPES[ext]
            elif web.gevent and isinstance(web.gevent.getcurrent(), web.gevent.Greenlet):
                data, mime = web.gevent.get_hub().threadpool.apply(_resize, (raw, ext))
            else:
                data, mime = _resize(raw, ext)
            if not original:
                web.remember_preview(key, data, mime)
        except Exception:
            abort(404)
    if version != page_favorites.revision(book, fmt):
        abort(409)
    response = make_response(data)
    response.mimetype = mime
    response.headers['Cache-Control'] = 'private, no-store'
    return response


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='page-favorite-undo-v1')


def undo_token(rows):
    fields = ('user_id', 'book_id', 'book_uuid', 'format', 'name', 'page', 'wide', 'revision', 'digest')
    records = []
    for row in rows:
        values = {field: getattr(row, field) for field in fields}
        records.append(dict(values, created_at=row.created_at.isoformat()))
    return _serializer().dumps(records)


def remove():
    body = request.get_json(silent=True)
    if (not isinstance(body, dict) or set(body) != {'id'} or type(body['id']) is not int
            or not 0 < body['id'] < 2**63):
        abort(400)
    query = _owned().filter_by(id=body['id'])
    row = query.first()
    if not row:
        abort(404)
    _book(row.book_id, row.book_uuid)
    token = undo_token([row])
    if query.delete(synchronize_session=False) != 1:
        ub.session.rollback()
        abort(409)
    ub.session.commit()
    response = jsonify(undo=token)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


def restore():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or set(body) != {'undo'} or not isinstance(body['undo'], str):
        abort(400)
    response = jsonify(id=restore_rows(body['undo']))
    response.headers['Cache-Control'] = 'private, no-store'
    return response


def restore_rows(token, scope=None):
    if not isinstance(token, str):
        abort(400)
    try:
        records = _serializer().loads(token, max_age=60)
    except BadData:
        abort(400)
    rows = []
    for values in records:
        if current_user.is_anonymous or values['user_id'] != current_user.id:
            abort(403)
        if scope and any(values[field] != value for field, value in scope.items()):
            abort(409)
        _book(values['book_id'], values['book_uuid'])
        values['created_at'] = datetime.fromisoformat(values['created_at'])
        rows.append(ub.PageFavorite(**values))
    try:
        ub.session.add_all(rows)
        ub.session.commit()
    except IntegrityError:
        ub.session.rollback()
        abort(409)
    return rows[0].id
