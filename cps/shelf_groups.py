"""Apply explicit membership changes to the current user's private manual shelves."""
from datetime import datetime

from flask import abort
from flask_login import current_user
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError, OperationalError
from werkzeug.exceptions import HTTPException

from . import calibre_db, db, shelf_center, ub


def _ids(values, limit):
    if (not isinstance(values, list) or len(values) > limit
            or any(type(i) is not int or not 0 < i < 2**63 for i in values)
            or len(values) != len(set(values))):
        abort(400)
    return values


def _memberships(ids, visible):
    link = ub.BookShelf
    counts = (calibre_db.session.query(link.shelf, func.count(link.book_id.distinct()))
              .join(ub.Shelf, ub.Shelf.id == link.shelf)
              .join(db.Books, db.Books.id == link.book_id)
              .filter(ub.Shelf.user_id == current_user.id, ub.Shelf.is_public == 0, visible)
              .group_by(link.shelf))
    totals = dict(counts.all())
    selected = dict(counts.filter(link.book_id.in_(ids)).all()) if ids else {}
    return [dict(id=row.id, name=row.name, count=totals.get(row.id, 0), selected=selected.get(row.id, 0))
            for row, _ in shelf_center._ordered() if isinstance(row, ub.Shelf)]


def _change(ids, add, remove):
    keys = add + remove
    owned = (ub.session.query(ub.Shelf).filter_by(user_id=current_user.id, is_public=0)
             .filter(ub.Shelf.id.in_(keys)).all())
    if len(owned) != len(keys):
        abort(404)
    link = ub.BookShelf
    maxima = dict(ub.session.query(link.shelf, func.max(link.order)).filter(
        link.shelf.in_(add)).group_by(link.shelf).all()) if add else {}
    pairs = (ub.session.query(link.shelf, link.book_id)
             .filter(link.shelf.in_(keys), link.book_id.in_(ids)))
    existing = set(pairs.all())
    for row in owned:
        if row.id in add:
            new = [key for key in ids if (row.id, key) not in existing]
            if not new:
                continue
            offset = maxima.get(row.id) or 0
            ub.session.bulk_insert_mappings(link, [
                dict(shelf=row.id, book_id=key, order=offset + n) for n, key in enumerate(new, 1)])
        else:
            deleted = (ub.session.query(link).filter(link.shelf == row.id, link.book_id.in_(ids))
                       .delete(synchronize_session=False))
            if not deleted:
                continue
        row.last_modified = datetime.utcnow()


def handle():
    data = shelf_center._record()
    if type(data.get("account")) is not int or data["account"] != current_user.id:
        abort(403)
    action = data.get("action")
    if action not in ("list", "create", "update"):
        abort(400)
    allowed = {"create": {"name"}, "update": {"add", "remove", "later"}, "list": set()}
    if set(data) - {"action", "ids", "account"} - allowed[action]:
        abort(400)
    if "later" in data and type(data["later"]) is not bool:
        abort(400)
    ids = _ids(data.get("ids", []), 500)
    add, remove = _ids(data.get("add", []), 100), _ids(data.get("remove", []), 100)
    if action == "update" and (not ids or len(add) + len(remove) > 100 or set(add).intersection(remove)):
        abort(400)
    visible = calibre_db.common_filters()
    if ids and calibre_db.session.query(db.Books.id).filter(db.Books.id.in_(ids), visible).count() != len(ids):
        abort(404)
    created = None
    if action != "list":
        try:
            # This legacy link table has no unique index. Reserve the SQLite writer
            # before reading memberships and the next position, including on retries.
            if not ub.session.connection().connection.in_transaction:
                ub.session.execute(text("BEGIN IMMEDIATE"))
            if action == "create":
                row = ub.Shelf(name=shelf_center._name(data.get("name")), user_id=current_user.id, is_public=0)
                ub.session.add(row)
                ub.session.flush()
                created = row.id
                add = [created]
            if ids and (add or remove):
                _change(ids, add, remove)
            if "later" in data:
                for key in ids:
                    ub.set_personal_membership(current_user.id, key, "later", data["later"])
            ub.session.commit()
        except (HTTPException, IntegrityError, OperationalError) as error:
            ub.session.rollback()
            if isinstance(error, HTTPException):
                raise
            abort(409 if isinstance(error, IntegrityError) else 503)
    return shelf_center._response(shelves=_memberships(ids, visible), created=created)
