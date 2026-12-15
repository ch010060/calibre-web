"""Private references to individual pages, independent of reading progress."""
import hashlib
import os
from collections import Counter
from io import BytesIO

from flask import abort, jsonify, request
from flask_login import current_user
from PIL import Image

from . import calibre_db, ub
from .content_thumbs import PAGE_ORDER_VERSION


def revision(book, fmt):
    """Bind a manifest to the account, edition, file and server page ordering."""
    from .web import _comic_archive_path, _spread_archive

    archive = _spread_archive(book, fmt)
    if not archive:
        return None
    try:
        stat = os.stat(_comic_archive_path(book, fmt))
    except OSError:
        return None
    token = f"{archive}:{stat.st_ino}:{stat.st_ctime_ns}:{PAGE_ORDER_VERSION}"
    return hashlib.sha256(token.encode()).hexdigest()


def _wide(raw):
    """Read only the image header. Older Pillow builds lack an AVIF plugin."""
    try:
        with Image.open(BytesIO(raw)) as image:
            return image.width > image.height
    except Exception:
        # A simple AVIF has a single ImageSpatialExtentsProperty (FullBox).
        # Leave ambiguous grids in a single slot instead of guessing a size.
        if raw[4:8] == b'ftyp' and raw[8:12] in (b'avif', b'avis'):
            header = b'\x00\x00\x00\x14ispe\x00\x00\x00\x00'
            pos = raw.find(header)
            if pos >= 0 and pos == raw.rfind(header):
                size = raw[pos + len(header):pos + len(header) + 8]
                if len(size) == 8:
                    return int.from_bytes(size[:4], 'big') > int.from_bytes(size[4:], 'big')
        return False


def _members(book, fmt):
    from .web import _open_comic_archive

    names, extract = _open_comic_archive(book, fmt)
    counts = Counter(names)
    positions = {name: i for i, name in enumerate(names) if counts[name] == 1}
    return names, positions, extract


def _key(book, fmt):
    return dict(user_id=current_user.id, book_id=book.id, book_uuid=book.uuid, format=fmt)


def resolve(book, fmt, rows):
    """Resolve a group of favorites to 1-based server offsets without writing.

    Only a changed archive needs to be opened. Never associate a new image
    with an old favorite just because its page number or name was reused.
    """
    pages = {row.id: None for row in rows}
    if not pages:
        return pages
    version = revision(book, fmt)
    if not version:
        return pages
    key = _key(book, fmt)
    manifest = None
    for row in rows:
        if any(getattr(row, field) != value for field, value in key.items()):
            continue
        if row.revision == version:
            pages[row.id] = row.page
            continue
        if manifest is None:
            try:
                manifest = _members(book, fmt)
            except Exception:
                break
        _, positions, extract = manifest
        index = positions.get(row.name)
        if index is not None:
            try:
                if hashlib.sha256(extract(index)).hexdigest() == row.digest:
                    pages[row.id] = index + 1
            except Exception:
                continue
    if version != revision(book, fmt):
        return dict.fromkeys(pages)
    return pages


def _changes(book, fmt, payload):
    try:
        names, positions, extract = _members(book, fmt)
    except Exception:
        abort(409)
    changes = {}
    for item in payload["pages"]:
        if not isinstance(item, dict) or set(item) != {"name", "page"}:
            abort(400)
        name, page = item["name"], item["page"]
        if type(page) is not int or not 1 <= page <= 2147483647:
            abort(400)
        if name is None:
            # The fallback reader consumes the server's manifest directly.
            if page > len(names):
                abort(409)
            name = names[page - 1]
        if not isinstance(name, str) or not name or name in changes:
            abort(400)
        index = positions.get(name)
        if index is None:
            abort(409)
        if payload["active"]:
            try:
                raw = extract(index)
            except Exception:
                abort(409)
            if not raw:
                abort(409)
            changes[name] = dict(page=index + 1, digest=hashlib.sha256(raw).hexdigest(), wide=_wide(raw))
        else:
            changes[name] = None
    return changes


def _update(book, fmt, version):
    from . import page_gallery

    payload = request.get_json(silent=True)
    if isinstance(payload, dict) and set(payload) == {"revision", "undo"}:
        if payload["revision"] != version:
            abort(409)
        page_gallery.restore_rows(payload["undo"], _key(book, fmt))
        return None
    if (not isinstance(payload, dict) or set(payload) != {"revision", "active", "pages"}
            or type(payload["active"]) is not bool or not isinstance(payload["pages"], list)
            or not 1 <= len(payload["pages"]) <= 2):
        abort(400)
    if payload["revision"] != version:
        abort(409)
    # Validate both members and read their digests before acquiring a write lock.
    changes = _changes(book, fmt, payload)
    key = _key(book, fmt)
    model = ub.PageFavorite
    removed = []
    try:
        for name, values in changes.items():
            member = dict(key, name=name)
            query = ub.session.query(model).filter_by(**member)
            if values is None:
                row = query.first()
                if row:
                    if query.filter_by(id=row.id).delete(synchronize_session=False) != 1:
                        abort(409)
                    removed.append(row)
            else:
                # An explicit save of a replaced image gets a fresh ID. Network
                # retries for the same page preserve creation time and ordering.
                query.filter(model.digest != values["digest"]).delete(synchronize_session=False)
                ub.session.execute(model.__table__.insert().prefix_with("OR IGNORE").values(
                    **member, **values, revision=version))
                query.filter(model.revision != version).update(
                    dict(revision=version, page=values["page"]), synchronize_session=False)
        if revision(book, fmt) != version:
            abort(409)
        undo = page_gallery.undo_token(removed) if removed else None
        ub.session.commit()
        return undo
    except Exception:
        ub.session.rollback()
        raise


def book_state(book_id, book_format):
    if current_user.is_anonymous:
        abort(403)
    fmt = book_format.lower()
    if fmt not in ("cbz", "cbr", "cbt") or not 0 < book_id < 2**63:
        abort(404)
    book = calibre_db.get_filtered_book(book_id)
    if not book or not book.uuid:
        abort(404)
    version = revision(book, fmt)
    if not version:
        abort(404)
    undo = _update(book, fmt, version) if request.method == "POST" else None
    rows = (ub.session.query(ub.PageFavorite).filter_by(**_key(book, fmt))
            .order_by(ub.PageFavorite.id).all())
    pages = resolve(book, fmt, rows)
    if revision(book, fmt) != version:
        abort(409)
    items = [dict(id=row.id, name=row.name, page=pages[row.id], wide=row.wide) for row in rows if pages[row.id]]
    unresolved = [dict(id=row.id, page=row.page) for row in rows if not pages[row.id]]
    response = jsonify(revision=version, items=items, unresolved=unresolved, undo=undo)
    response.headers["Cache-Control"] = "private, no-store"
    return response
