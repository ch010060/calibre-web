"""Account-local shelf definitions. Membership is evaluated only on demand."""
import json

from flask import abort, jsonify, make_response, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from . import calibre_db, config, db, library_query, smart_filters, ub
from .render_template import render_title_template


def _owned(kind, key):
    if current_user.is_anonymous:
        abort(403)
    if type(key) is not int or not 0 < key < 2**63 or kind not in ("smart", "manual"):
        abort(400)
    model = ub.SmartShelf if kind == "smart" else ub.Shelf
    query = ub.session.query(model).filter_by(user_id=current_user.id, id=key)
    if kind == "manual":
        query = query.filter_by(is_public=0)
    row = query.first()
    if not row:
        abort(404)
    return row


def _key(row):
    return ("smart", str(row.id)) if isinstance(row, ub.SmartShelf) else ("manual", row.uuid)


def _pref(row):
    kind, ref = _key(row)
    keys = dict(user_id=current_user.id, kind=kind, reference=ref)
    pref = ub.session.query(ub.ShelfPreference).filter_by(**keys).first()
    if pref is None:
        pref = ub.ShelfPreference(**keys)
        ub.session.add(pref)
    return pref


def set_home(kind, key, active):
    if type(active) is not bool:
        abort(400)
    _pref(_owned(kind, key)).home = active


def _ordered():
    if current_user.is_anonymous:
        abort(403)
    uid = current_user.id
    rows = ub.session.query(ub.Shelf).filter_by(user_id=uid, is_public=0).order_by(ub.Shelf.id).all()
    rows.extend(ub.session.query(ub.SmartShelf).filter_by(user_id=uid).order_by(ub.SmartShelf.id))
    prefs = {(p.kind, p.reference): p for p in ub.session.query(ub.ShelfPreference).filter_by(user_id=uid)}
    pairs = [(row, prefs.get(_key(row))) for row in rows]
    return sorted(pairs, key=lambda pair: pair[1].position if pair[1] and pair[1].position is not None else len(rows) + len(prefs))


def _item(row, pref, details=False):
    kind = _key(row)[0]
    smart = kind == "smart"
    url = (url_for("web.books_list", data="smart", sort_param="stored", book_id=row.id)
           if smart else url_for("shelf.show_shelf", shelf_id=row.id))
    rules = json.loads(row.rules_json) if smart else {}
    item = dict(id=row.id, kind=kind, name=row.name, url=url, rules=rules,
                sort=row.sort if smart else "new", pinned=not pref or bool(pref.pinned),
                home=bool(pref and pref.home), summary="")
    if details and smart:
        try:
            item["summary"] = smart_filters.summary(rules)
        except ValueError:
            item["summary"] = "條件已失效，請編輯書架"
    return item


def list_items(details=False):
    return [_item(row, pref, details) for row, pref in _ordered()]


def pins():
    pairs = _ordered()
    if not any(pref or isinstance(row, ub.SmartShelf) for row, pref in pairs):
        return None
    result = []
    for row, pref in pairs:
        if not pref or pref.pinned:
            item = _item(row, pref)
            result.append({k: item[k] for k in ("kind", "id", "name", "url")})
    return result


def _sort(sort, rules):
    fields = library_query.column_order(calibre_db.session, sort, config.config_read_column)
    if fields:
        return fields
    if sort not in ("new", "old", "pubnew", "pubold"):
        abort(400)
    stamp = db.Books.pubdate if sort.startswith("pub") else db.Books.timestamp
    source = rules.get("source", {}).get("kind")
    if sort in ("new", "old") and source in ("personal-later", "personal-favorite"):
        model = ub.PersonalShelf
        date = model.later_at if source == "personal-later" else model.favorite_at
        query = (calibre_db.session.query(date)
                 .filter(model.user_id == current_user.id, model.book_id == db.Books.id)
                 .correlate(db.Books))
        stamp = query.scalar_subquery() if hasattr(query, "scalar_subquery") else query.as_scalar()
    return [stamp.desc(), db.Books.id.desc()] if sort.endswith("new") else [stamp, db.Books.id]


def book_query(item):
    if item["kind"] == "manual":
        return (calibre_db.session.query(db.Books).join(ub.BookShelf, ub.BookShelf.book_id == db.Books.id)
                .filter(ub.BookShelf.shelf == item["id"], calibre_db.common_filters())
                .order_by(ub.BookShelf.order, db.Books.id))
    rules = item["rules"]
    return smart_filters.query(rules).order_by(*_sort(item["sort"], rules))


def _response(**values):
    response = jsonify(**values)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _record():
    if current_user.is_anonymous:
        abort(403)
    if request.content_length and request.content_length > 128 * 1024:
        abort(413)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


def _visible(data):
    rules = smart_filters.normalize(data.get("rules"))
    sort = data.get("sort", "new")
    if not rules or not isinstance(sort, str):
        abort(400)
    _sort(sort, rules)
    return dict(kind="smart", sort=sort, rules=rules)


def preview():
    data = _record()
    try:
        values = {}
        if "rules" in data:
            sort = data.get("sort", "new")
            if not isinstance(sort, str):
                abort(400)
            query, values["summary"] = smart_filters.preview_query(data["rules"])
            query = query.order_by(*_sort(sort, data["rules"]))
        else:
            item = _item(_owned(data.get("kind"), data.get("id")), None)
            query = book_query(item)
        query = query.with_entities(db.Books.id)
        count = query.order_by(None).count()
        covers = [url_for("web.get_cover", book_id=key) for key, in query.limit(4)]
        return _response(count=count, covers=covers, **values)
    except ValueError:
        abort(400)


def _name(value, original=None):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100 or not value.isprintable():
        abort(400)
    value = value.strip()
    for model in (ub.Shelf, ub.SmartShelf):
        query = ub.session.query(model).filter_by(user_id=current_user.id, name=value)
        if model is ub.Shelf:
            query = query.filter_by(is_public=0)
        if isinstance(original, model):
            query = query.filter(model.id != original.id)
        if query.first():
            abort(409)
    return value


def _save(data):
    if data.get("kind", "smart") != "smart":
        abort(400)
    item = _visible(data)
    row = _owned("smart", data["id"]) if data.get("id") is not None else None
    name = _name(data.get("name"), row)
    for flag in ("pinned", "home"):
        if flag in data and type(data[flag]) is not bool:
            abort(400)
    if row is None:
        row = ub.SmartShelf(user_id=current_user.id)
        ub.session.add(row)
    row.name = name
    row.rules_json = json.dumps(item["rules"], ensure_ascii=False)
    row.sort = item["sort"]
    ub.session.flush()
    pref = _pref(row)
    for flag in ("pinned", "home"):
        if flag in data:
            setattr(pref, flag, data[flag])
    return row


def _action(data):
    op = data.get("action")
    if op == "save":
        return _save(data)
    row = _owned(data.get("kind"), data.get("id"))
    if op in ("home", "pin"):
        if type(data.get("active")) is not bool:
            abort(400)
        setattr(_pref(row), "home" if op == "home" else "pinned", data["active"])
    elif op == "rename":
        row.name = _name(data.get("name"), row)
    elif op == "duplicate":
        name = _name(data.get("name"))
        if isinstance(row, ub.SmartShelf):
            copy = ub.SmartShelf(name=name, user_id=current_user.id, rules_json=row.rules_json, sort=row.sort)
        else:
            copy = ub.Shelf(name=name, user_id=current_user.id, is_public=0)
            links = (calibre_db.session.query(ub.BookShelf).join(db.Books, db.Books.id == ub.BookShelf.book_id)
                     .filter(ub.BookShelf.shelf == row.id, calibre_db.common_filters(allow_show_archived=True)))
            for entry in links:
                copy.books.append(ub.BookShelf(book_id=entry.book_id, order=entry.order))
        ub.session.add(copy)
    elif op in ("up", "down"):
        rows = [r for r, _ in _ordered()]
        pos = rows.index(row)
        dest = pos + (1 if op == "down" else -1)
        if 0 <= dest < len(rows):
            rows[pos], rows[dest] = rows[dest], rows[pos]
            for index, target in enumerate(rows):
                _pref(target).position = index
    elif op == "delete":
        kind, ref = _key(row)
        ub.session.query(ub.ShelfPreference).filter_by(
            user_id=current_user.id, kind=kind, reference=ref).delete()
        if kind == "manual":
            ub.session.add(ub.ShelfArchive(uuid=row.uuid, user_id=row.user_id))
        ub.session.delete(row)
    else:
        abort(400)


def action():
    data = _record()
    try:
        row = _action(data)
        result = {"ok": True}
        if row is not None:
            result.update(id=row.id, url=_item(row, None)["url"])
        ub.session.commit()
        return _response(**result)
    except (ValueError, IntegrityError) as exc:
        ub.session.rollback()
        abort(409 if isinstance(exc, IntegrityError) else 400)


def render_smart(book_id, page, sort_param):
    if not str(book_id).isascii() or not str(book_id).isdigit() or len(str(book_id)) > 19:
        abort(404)
    row = _owned("smart", int(book_id))
    pref = ub.session.query(ub.ShelfPreference).filter_by(
        user_id=current_user.id, kind="smart", reference=str(row.id)).first()
    item = _item(row, pref)
    sort = row.sort if sort_param == "stored" else sort_param
    try:
        ids = smart_filters.query(item["rules"]).with_entities(db.Books.id)
        predicate = db.Books.id.in_(ids)
    except ValueError:
        predicate = db.Books.id == -1
        item["invalid"] = True
    entries, _, pagination = calibre_db.fill_indexpage(
        page, 0, db.Books, predicate, _sort(sort, item["rules"]), True, config.config_read_column)
    response = make_response(render_title_template(
        "index.html", page="smart", id=row.id, smart_shelf_id=row.id, smart_item=item,
        order=sort, title=row.name, entries=entries, random=[], pagination=pagination))
    response.headers["Cache-Control"] = "private, no-store"
    return response
