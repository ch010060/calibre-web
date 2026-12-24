"""Account-scoped collection views. No archive, search or reader calls on browse."""
from datetime import datetime
from hashlib import sha256

from flask import abort, current_app, g, make_response, request, url_for
from flask_babel import gettext as _
from flask_login import current_user
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import func, text
from sqlalchemy.orm import selectinload

from . import calibre_db, config, db, home_history, personal_shelves, shelf_center, ub
from .cover_cache import cover_version
from .language_badges import cover_languages
from .library_progress import _page_counts
from .render_template import render_title_template


def _members():
    return {r.book_id: r for r in ub.session.query(ub.PersonalShelf).filter_by(
        user_id=current_user.id).order_by(*personal_shelves.later_order()).populate_existing()}


def _version(rows):
    # Include both membership timestamps. Even a remove + re-add invalidates old edits.
    values = [(i, r.favorite_at, r.later_at, r.later_rank, r.later_pinned) for i, r in rows.items()]
    return sha256(repr(sorted(values)).encode()).hexdigest()


def _position(row, latest, completed):
    page = latest.get("page") or 1
    if page > 1 and not latest.get("finished"):
        return ("rereading" if completed else "reading"), page
    if completed:
        if row.later_at and (not completed.get("when") or row.later_at >= completed["when"]):
            return "again", 1
        return "done", 1
    return "new", 1


def _summary(rows, *, visible=None):
    """Share queue status with the gallery, which already checked book access and format."""
    scoped = visible is not None
    if not scoped:
        visible = personal_shelves._visible(rows)
    keys = list(visible)
    counts = {}
    for start in range(0, len(keys), 800):
        counts.update(_page_counts(keys[start:start + 800]))
    history = home_history.records(current_user.id, visible, scoped_counts=counts if scoped else None)
    latest = {r["book_id"]: r for r in reversed(history)}
    completed = {r["book_id"]: r for r in reversed(history) if r["finished"]}
    items = {}
    for key in rows:
        if key not in visible:
            continue
        recent = latest.get(key, {})
        status, page = _position(rows[key], recent, completed.get(key))
        formats = visible[key]["formats"]
        fmt = recent.get("format") or next((f for f in home_history.FORMATS if f in formats), None)
        total = counts.get(key) or recent.get("total")
        if total and page > total:
            total = None
        items[key] = dict(id=key, status=status, page=page, total=total,
                          pinned=bool(rows[key].later_pinned), format=fmt,
                          last=recent.get("when") or datetime.min)
    return items


def _decorate(items, ids):
    if not ids:
        return
    badges = cover_languages(ids, current_user)
    stars = {}
    if current_user.role_viewer():
        model = ub.PageFavorite
        stars = {(key, uuid): n for key, uuid, n in ub.session.query(
            model.book_id, model.book_uuid, func.count(model.id)).filter(
                model.user_id == current_user.id, model.book_id.in_(ids)).group_by(model.book_id, model.book_uuid)}
    books = calibre_db.session.query(db.Books).options(selectinload(db.Books.authors)).filter(
        db.Books.id.in_(ids), calibre_db.common_filters())
    for book in books:
        card = items[book.id]
        reader = None
        if card["format"] and current_user.role_viewer():
            reader = url_for("web.read_book", book_id=book.id, book_format=card["format"],
                             source="collection" if card["status"] in ("again", "done") else None)
        card.update(title=book.title, author="、".join(a.name.replace("|", ",") for a in book.authors),
                    language=badges.get(book.id), stars=stars.get((book.id, book.uuid), 0),
                    gallery=url_for("web.show_book", book_id=book.id), reader=reader,
                    cover=url_for("web.get_cover", book_id=book.id, resolution="lg",
                                  c=cover_version(config, book.path, book.last_modified)))


def _samples():
    if not current_user.role_viewer() or not getattr(config, "config_content_thumbs_enabled", False):
        return []
    model = ub.PageFavorite
    rows = ub.session.query(model).filter_by(user_id=current_user.id).order_by(
        model.created_at.desc(), model.id.desc()).limit(30).all()
    if not rows:
        return []
    from .page_gallery import _books
    books = _books((r.book_id for r in rows), details=True)
    return [dict(title=books[r.book_id, r.book_uuid].title,
                 url=url_for("web.favorite_gallery", by="book", book=r.book_id),
                 thumb=url_for("web.favorite_thumb", favorite_id=r.id))
            for r in rows if (r.book_id, r.book_uuid) in books][:3]


def render(tab):
    if current_user.is_anonymous:
        abort(403)
    if request.headers.get("X-Library-Prefetch") == "page":
        g.prefetch_page = True
    rows = _members()
    items = _summary(rows)
    later = [i for i in items if rows[i].later_at]
    favorites = sorted((i for i in items if rows[i].favorite_at),
                       key=lambda i: (rows[i].favorite_at, i), reverse=True)
    queue = tab == "later"
    keys = list(later if queue else favorites)
    mode = request.args.get("filter", "")
    order = request.args.get("order", "")
    if mode in ("short", "long"):
        keys = [i for i in keys if items[i]["total"] and (
            items[i]["total"] <= 40 if mode == "short" else items[i]["total"] >= 100)]
    elif mode in ("new", "reading", "done", "again", "rereading"):
        keys = [i for i in keys if items[i]["status"] == mode]
    else:
        mode = ""
    if order in ("short", "remaining"):
        def size(i):
            card = items[i]
            if not card["total"]:
                return float("inf")
            return card["total"] - (card["page"] - 1 if order == "remaining" else 0)
        keys.sort(key=size)
    elif order in ("recent", "old"):
        keys.sort(key=lambda i: (rows[i].later_at if queue else rows[i].favorite_at, i),
                  reverse=order == "recent")
    else:
        order = ""
    if queue:
        keys.sort(key=lambda i: not items[i]["pinned"])
    limit = min(100, max(1, int(config.config_books_per_page or 60)))
    start = request.args.get("start", type=int)
    if start not in keys:
        start = None
    if start is not None:
        keys = keys[keys.index(start):]
    pages = max(1, (len(keys) + limit - 1) // limit)
    page = max(1, min(request.args.get("page", 1, type=int), pages))
    offset = (page - 1) * limit
    window = keys[offset:offset + limit]
    resume = max((i for i in keys if items[i]["status"] in ("reading", "rereading")),
                 key=lambda i: items[i]["last"], default=None)
    _decorate(items, set(window + later[:3] + ([resume] if resume else [])))
    cards = [items[i] for i in window if "title" in items[i]]
    custom = queue and not order and not mode and start is None
    if custom:
        for index, card in enumerate(cards, offset):
            for direction, pos in (("up", index - 1), ("down", index + 1)):
                if 0 <= pos < len(keys) and items[keys[pos]]["pinned"] == card["pinned"]:
                    card[direction] = keys[pos]
    first = next((c for c in cards if c["reader"]), None)
    # Keep P4-1's bounded snapshot even after finishing removes items on previous pages.
    playable = [i for i in keys if items[i]["format"]] if current_user.role_viewer() else []
    begin = max(0, playable.index(first["id"]) - 450) if first and len(playable) > 1000 else 0
    sequence = playable[begin:begin + 1000]
    more_id = playable[begin + 1000] if begin + 1000 < len(playable) else None
    if not queue and resume not in sequence:
        resume = None
    hero = items.get(resume)
    later_ids = [i for i in later if items[i]["format"]] if current_user.role_viewer() and not queue else []
    result = make_response(render_title_template(
        "collections.html", title=_("My Shelves"), page="collections", collection_nav=tab,
        cards=cards, queue=queue, version=_version(rows), custom=custom, sequence=sequence,
        resume=hero if hero and hero.get("reader") else None, first=first, more_id=more_id,
        anchor=start, later_sequence=later_ids[:1000], later_more=later_ids[1000] if len(later_ids) > 1000 else None,
        samples=[] if queue else _samples(),
        upcoming=[items[i] for i in later[:3] if "title" in items[i]],
        total=len(keys), offset=offset, page_number=page, pages=pages, page_size=limit, mode=mode, order=order,
        compact=queue or request.args.get("view") == "list"))
    result.headers["Cache-Control"] = "private, no-store"
    return result


def _reorder(rows, key, action, target):
    ids = [k for k, row in rows.items() if row.later_at]
    if key not in ids:
        abort(409)
    row = rows[key]
    if action == "pin":
        row.later_pinned = not row.later_pinned
        ids.remove(key)
        ids.insert(0, key)
    else:
        if type(target) is not int or target not in ids or bool(row.later_pinned) != bool(rows[target].later_pinned):
            abort(400)
        position = ids.index(target)
        ids.remove(key)
        ids.insert(position, key)
    for rank, book_id in enumerate(ids):
        rows[book_id].later_rank = rank


def update():
    data = shelf_center._record()
    uid = current_user.id
    if type(data.get("account")) is not int or data["account"] != uid:
        abort(403)
    action, kind = data.get("action"), data.get("kind")
    if action not in ("pin", "move", "remove", "restore") or kind not in ("favorite", "later"):
        abort(400)
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="personal-collection-undo")
    ids = data.get("ids")
    if action == "restore":
        try:
            saved = signer.loads(data.get("token") or "", max_age=60)
        except (BadData, TypeError, AttributeError):
            abort(400)
        if saved["account"] != uid or saved["kind"] != kind:
            abort(403)
        ids = [r[0] for r in saved["items"]]
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 100
            or any(type(i) is not int or not 0 < i < 2**63 for i in ids) or len(set(ids)) != len(ids)):
        abort(400)
    required = set(ids)
    if action == "move":
        target = data.get("target")
        if type(target) is not int or not 0 < target < 2**63:
            abort(400)
        required.add(target)
    if set(personal_shelves._visible(required)) != required:
        abort(404)
    token = None
    try:
        # Reserve the SQLite writer before comparing the snapshot across devices.
        if not ub.session.connection().connection.in_transaction:
            ub.session.execute(text("BEGIN IMMEDIATE"))
        rows = _members()
        version = _version(rows)
        if version != data.get("version") or (action == "restore" and saved["version"] != version):
            abort(409)
        if action in ("pin", "move"):
            if len(ids) != 1 or kind != "later":
                abort(400)
            _reorder(rows, ids[0], action, data.get("target"))
        elif action == "remove":
            removed = []
            for key in ids:
                row = rows.get(key)
                stamp = getattr(row, kind + "_at", None)
                if not stamp:
                    abort(409)
                removed.append((key, stamp.isoformat(), row.later_rank, row.later_pinned))
                ub.set_personal_membership(uid, key, kind, False)
        else:
            for key, stamp, rank, pinned in saved["items"]:
                ub.set_personal_membership(uid, key, kind, True)
                values = {kind + "_at": datetime.fromisoformat(stamp)}
                if kind == "later":
                    values.update(later_rank=rank, later_pinned=pinned)
                ub.session.query(ub.PersonalShelf).filter_by(user_id=uid, book_id=key).update(values)
        ub.session.flush()
        version = _version(_members())
        if action == "remove":
            token = signer.dumps(dict(account=uid, kind=kind, version=version, items=removed))
        ub.session.commit()
    except Exception:
        ub.session.rollback()
        raise
    return shelf_center._response(version=version, undo=token)
