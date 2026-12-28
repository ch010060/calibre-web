"""Built-in personal shelves never resolve a shared or private shelf by name."""
from flask import abort, jsonify, request
from flask_login import current_user
from sqlalchemy import and_, func

from . import calibre_db, db, home_history, ub
from .library_progress import comic_bookmark_filter


def later_order():
    model = ub.PersonalShelf
    return (func.coalesce(model.later_pinned, False).desc(), model.later_rank.is_(None),
            model.later_rank, model.later_at.desc(), model.book_id.desc())


def ids(user_id, visible=None):
    """Use the same personal reading order for the home preview and full queue."""
    shelves = {}
    for kind, column in (("favorite", ub.PersonalShelf.favorite_at), ("later", ub.PersonalShelf.later_at)):
        query = (ub.session.query(ub.PersonalShelf.book_id)
                 .filter(ub.PersonalShelf.user_id == user_id, column.isnot(None))
                 .order_by(*(later_order() if kind == "later" else (column.desc(), ub.PersonalShelf.book_id.desc()))))
        shelves[kind] = [key for key, in query if visible is None or key in visible]
    return shelves


def in_progress(rows, hidden):
    """Only the newest visit counts. A cover preview does not start a read."""
    latest = {}
    for row in rows:
        latest.setdefault(row["book_id"], row)
    return [key for key, row in latest.items()
            if key not in hidden and not row["finished"] and (row["page"] or 0) > 1]


def _reading_candidates(user_id):
    # A completed book keeps its bookmark. Avoid reloading every finished
    # session on each navigation just to obtain the continue-reading count.
    history = ub.ComicHistory
    active = ub.session.query(history.book_id).filter_by(user_id=user_id, finished=False)
    recorded = ub.session.query(history).filter(history.user_id == user_id,
                                                history.book_id == ub.Bookmark.book_id,
                                                history.format == func.lower(ub.Bookmark.format))
    legacy = ub.session.query(ub.Bookmark.book_id).filter(comic_bookmark_filter(user_id), ~recorded.exists())
    return {key for key, in active.union(legacy)}


def _visible(keys):
    # Keep all allowed formats for favorites but verify comic formats for progress.
    if not keys:
        return {}
    visible = {}
    candidates = list(keys)
    query = (calibre_db.session.query(db.Books.id, db.Data.format)
             .outerjoin(db.Data, and_(db.Data.book == db.Books.id, db.Data.format.in_(("CBZ", "CBR", "CBT"))))
             .filter(calibre_db.common_filters()))
    for start in range(0, len(candidates), 800):
        for key, fmt in query.filter(db.Books.id.in_(candidates[start:start + 800])):
            book = visible.setdefault(key, {"formats": set()})
            if fmt:
                book["formats"].add(fmt.lower())
    return visible


def reading_ids():
    uid = current_user.id
    return _reading(uid, _visible(_reading_candidates(uid)))


def _reading(uid, visible):
    if not visible:
        return []
    rows = home_history.records(uid, visible, resume_only=True)
    hidden = {key for key, in ub.session.query(ub.HomeSignal.book_id).filter_by(user_id=uid, hidden=True)}
    return in_progress(rows, hidden)


def state():
    if current_user.is_anonymous:
        abort(403)
    uid = current_user.id
    expected = request.headers.get("X-Library-Account")
    if expected is not None and expected != str(uid):
        abort(409)
    if request.method == "POST":
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) != {"id", "kind", "active"}:
            abort(400)
        key, kind, active = payload["id"], payload["kind"], payload["active"]
        if (type(key) is not int or not 0 < key < 2**63 or type(active) is not bool
                or kind not in ("favorite", "later")):
            abort(400)
        if not calibre_db.session.query(db.Books.id).filter(
                db.Books.id == key, calibre_db.common_filters()).first():
            abort(404)
        ub.set_personal_membership(uid, key, kind, active)
        ub.session.commit()

    shelves = ids(uid)
    candidates = set(shelves["favorite"]).union(shelves["later"])
    custom = {}
    pairs = (ub.session.query(ub.Shelf.id, ub.BookShelf.book_id)
             .outerjoin(ub.BookShelf, ub.BookShelf.shelf == ub.Shelf.id)
             .filter(ub.Shelf.user_id == uid, ub.Shelf.is_public == 0))
    for shelf, key in pairs:
        members = custom.setdefault(shelf, set())
        if key is not None:
            members.add(key)
            candidates.add(key)
    reading = _reading_candidates(uid)
    visible = _visible(candidates | reading)
    data = {kind: [k for k in keys if k in visible] for kind, keys in shelves.items()}
    data["reading"] = _reading(uid, {k: visible[k] for k in reading if k in visible})
    data["custom"] = [dict(id=shelf, count=len(members.intersection(visible)))
                      for shelf, members in custom.items()]
    if current_user.role_viewer():
        from . import page_gallery
        count = page_gallery.visible_counts()
        if count:
            data["page_count"] = count
    from . import shelf_center
    pinned = shelf_center.pins()
    if pinned is not None:
        data["pins"] = pinned
    response = jsonify(data)
    response.headers["Cache-Control"] = "private, no-store"
    return response
