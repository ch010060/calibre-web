"""Book-scoped AI annotations. Only a local batch may propose a tag."""
import secrets

from flask import abort, url_for
from flask_login import current_user
from sqlalchemy import and_, exists, func, literal_column, select

from . import advanced_preferences, calibre_db, db, ub


def _manual(book_id, key):
    # Compare the full namespace too: character:X and work:X are distinct.
    link = db.books_tags_link.alias("manual_link")
    tag = db.Tags.__table__.alias("manual_tag")
    return exists().where(and_(link.c.book == book_id, link.c.tag == tag.c.id,
                               func.trim(func.cw_fold(tag.c.name)) == key))


def _live():
    """Validate both identities on every read, including external library edits."""
    row = ub.AITag.__table__.c
    books, tags = db.Books.__table__, db.Tags.__table__
    tables = (ub.AITag.__table__
              .join(books, and_(books.c.id == row.book_id, books.c.uuid == row.book_uuid))
              .join(tags, and_(tags.c.id == row.tag_id, tags.c.name.collate("BINARY") == row.tag_name)))
    valid = and_(row.book_uuid != "", ~_manual(row.book_id, row.tag_key))
    denied = [t for t in current_user.list_denied_tags() if t]
    if denied:
        valid = and_(valid, tags.c.name.notin_(denied))
    return tables, valid


def accepted_links():
    """The caller must apply common_filters() to the outer book query."""
    tables, valid = _live()
    row = ub.AITag.__table__.c
    return (select([row.book_id.label("book"), row.tag_id.label("tag")]).select_from(tables)
            .where(and_(valid, row.state.in_(("accepted", "promoted")))))


def stage(library, connection, book_id, book_uuid, tag_id, tag_name, *, accepted=False):
    """Offline batch only. Refuse stale or manual labels; retries preserve reviews."""
    if not book_uuid or not tag_name or type(accepted) is not bool:
        raise ValueError("Missing or invalid annotation identity")
    match = library.query(db.Books.id, func.trim(func.cw_fold(db.Tags.name))).join(db.Tags, db.Tags.id == tag_id).filter(
        db.Books.id == book_id, db.Books.uuid == book_uuid,
        db.Tags.name.collate("BINARY") == tag_name, ~_manual(book_id, func.trim(func.cw_fold(tag_name))))
    identity = match.first()
    if not identity:
        return False
    row = ub.AITag.__table__
    statement = row.insert().values(book_id=book_id, book_uuid=book_uuid, tag_id=tag_id, tag_name=tag_name,
                                    state="accepted" if accepted else "pending").prefix_with("OR IGNORE")
    if connection.execute(statement).rowcount == 1:
        return True
    # A rename can reclaim the ID, and re-creating a tag can reclaim the key.
    c = row.c
    conflicts = connection.execute(select([c.tag_id, c.tag_name, c.version]).where(and_(
        c.book_id == book_id, c.book_uuid == book_uuid, (c.tag_id == tag_id) | (c.tag_key == identity[1])))).fetchall()
    for old in conflicts:
        if library.query(db.Tags.id).filter(db.Tags.id == old.tag_id,
                                            db.Tags.name.collate("BINARY") == old.tag_name).first():
            return False
    for old in conflicts:
        connection.execute(row.delete().where(and_(c.book_id == book_id, c.book_uuid == book_uuid,
                                                   c.tag_id == old.tag_id, c.version == old.version)))
    return connection.execute(statement).rowcount == 1


def _editor():
    return current_user.role_admin() or current_user.role_edit()


def _rows(book):
    tables, valid = _live()
    row = ub.AITag.__table__.c
    states = ("accepted", "promoted", "pending") if _editor() else ("accepted", "promoted")
    # Batches insert suggestions in confidence order. Keep promotions ahead of pending chips.
    query = (select([row.tag_id.label("id"), row.tag_name.label("name"), row.version, row.state])
             .select_from(tables).where(and_(valid, row.book_id == book.id, row.book_uuid == book.uuid,
                                            row.state.in_(states)))
             .order_by(row.state == "pending", literal_column("ai_tag.rowid")))
    return calibre_db.session.execute(query).fetchall()


def gallery(book):
    rows = _rows(book)
    data = advanced_preferences.gallery_tags([*book.tags, *rows])
    data.update(can_edit=bool(_editor()), ai_url=url_for("web.gallery_ai_tags", book_id=book.id,
                                                        account=current_user.id))
    by_id = {str(row.id): row for row in rows}
    for tag in data["tags"]:
        row = by_id.get(tag["id"])
        if row:
            tag.update(ai="pending" if row.state == "pending" else "accepted", version=row.version)
    return data


def review(book, data):
    """One compare-and-swap, including for undo. No client-supplied tag text."""
    if not _editor():
        abort(403)
    if not isinstance(data, dict) or set(data) != {"action", "id", "version"}:
        abort(400)
    action, code, version = data["action"], data["id"], data["version"]
    if (action not in ("accept", "undo") or not isinstance(code, str)
            or not isinstance(version, str) or len(version) > 128):
        abort(400)
    if not any(str(row.id) == code and row.version == version for row in _rows(book)):
        return False
    table = ub.AITag.__table__
    row = table.c
    uid = int(current_user.id)
    accept = action == "accept"
    guard = row.state == "pending" if accept else and_(row.state == "promoted", row.promoted_by == uid)
    statement = (table.update().where(and_(row.book_id == book.id, row.book_uuid == book.uuid,
                                           row.tag_id == int(code), row.version == version, guard))
                 .values(state="promoted" if accept else "pending", promoted_by=uid if accept else None,
                         version=secrets.token_hex(16)))
    with ub.session.get_bind().begin() as connection:
        return connection.execute(statement).rowcount == 1
