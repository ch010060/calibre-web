"""Keep comic read-throughs in the same transaction as the reader bookmark."""
import datetime
import json
import time

from sqlalchemy import func
from sqlalchemy.orm import defer

from . import calibre_db, config, db, ub
from .library_progress import _page_counts, comic_bookmark_filter


FORMATS = ("cbz", "cbr", "cbt")


def new_visit():
    # Server time gives the same ordering across devices with different clocks.
    return time.time_ns() // 1000


def position(form):
    """Validate the one-based history entry before touching either table."""
    try:
        visit = int(form["visit"])
        sequence = int(form["sequence"])
        page = int(form["bookmark"]) + 1
        total = int(form["total"])
    except (KeyError, ValueError, TypeError):
        return None
    if (not 0 < visit <= new_visit() or not 0 < sequence <= 2147483647
            or not 1 <= page <= total <= 2147483647 or form.get("finished") not in ("0", "1")):
        return None
    # Legacy unversioned readers explicitly toggle read status. Older checked
    # readers sent finished even on a jump to the back cover, without coverage.
    state = dict(visit=visit, sequence=sequence, page=page, total=total,
                 finished="base" not in form and form["finished"] == "1")
    if "seen" in form:
        if "base" not in form or len(form["seen"]) > 49152:
            return None
        try:
            pages = json.loads(form["seen"])
        except (ValueError, RecursionError, TypeError):
            return None
        if not isinstance(pages, list) or len(pages) > 4096 or not all(
                type(p) is int and 1 <= p <= total for p in pages):
            return None
        state.update(seen=pages, at_end=form["finished"] == "1" and page >= total - 1)
    return state


def completed_ids(user_id, book_id=None):
    """Map completed IDs to observed dates. Shared Calibre flags carry no personal date."""
    column_id = getattr(config, "config_read_column", 0)
    if column_id:
        column = db.cc_classes.get(column_id)
        if column is None:
            return {}
        field = column.book
        query = calibre_db.session.query(field).filter(column.value == ub.ReadBook.STATUS_FINISHED)
    else:
        field = ub.ReadBook.book_id
        query = ub.session.query(field, func.max(ub.ReadBook.completed_at)).filter_by(
            user_id=user_id, read_status=ub.ReadBook.STATUS_FINISHED).group_by(field)
    if book_id is not None:
        query = query.filter(field == book_id)
    return dict.fromkeys(key for key, in query) if column_id else dict(query.all())


def latest(user_id, book_id, fmt):
    return ub.session.query(ub.ComicHistory).filter_by(
        user_id=user_id, book_id=book_id, format=fmt).order_by(ub.ComicHistory.visit.desc()).first()


def version(row):
    return f"{row.visit}:{row.sequence}" if row else "0:0"


def save(user_id, book_id, fmt, state):
    """Called after the bookmark DELETE has acquired SQLite's writer lock."""
    model = ub.ComicHistory
    key = dict(user_id=user_id, book_id=book_id, format=fmt)
    row = latest(user_id, book_id, fmt)
    # A delayed first paint can race a write from a different open reader.
    if "base" in state and (not row or row.visit != state["visit"]) and state["base"] != version(row):
        return False
    if row and (state["visit"], state["sequence"]) <= (row.visit, row.sequence):
        return False
    if row and row.finished and row.visit == state["visit"]:
        # A later bookmark in this visit cannot clear a newly queued re-read.
        row.sequence = state["sequence"]
        state["finished"] = False
        return True
    # The SQLite writer lock also protects the union across devices. Never
    # estimate coverage from a bookmark or from a prior completed read-through.
    coverage = row.coverage if row and not row.finished and row.total == state["total"] else None
    if state.get("edition"):
        pages = set(state["seen"])
        if coverage and coverage["edition"] == state["edition"]:
            pages.update(coverage["pages"])
        total = state["total"]
        state["finished"] = state["at_end"] and total in pages and len(pages) * 5 >= total * 4
        coverage = dict(edition=state["edition"], pages=sorted(pages))
    # A newly queued re-read can finish directly on the final spread without
    # creating another history row. Only accepted updates may clear the queue.
    if state["finished"]:
        ub.set_personal_membership(user_id, book_id, "later", False)
    if row is None:
        prior = {} if state["finished"] else completed_ids(user_id, book_id)
        # The reader's finished flag can arrive before its first bookmark.
        # Only a completion predating this visit can be an earlier read-through.
        started = datetime.datetime(1970, 1, 1) + datetime.timedelta(microseconds=state["visit"])
        if book_id in prior and (prior[book_id] is None or prior[book_id] < started):
            ub.session.add(model(**key, visit=0, sequence=0, finished=True,
                                 updated_at=prior[book_id],
                                 page=state["total"], total=state["total"]))
    elif row.finished and state["finished"]:
        # Revisiting the last spread must not move the original finish date.
        row.visit, row.sequence = state["visit"], state["sequence"]
        return True
    if row is None or row.finished:
        row = model(**key)
        ub.session.add(row)
    row.visit, row.sequence = state["visit"], state["sequence"]
    row.finished = state["finished"]
    row.coverage = None if row.finished else coverage
    row.total = state["total"]
    row.page = row.total if row.finished else state["page"]
    row.updated_at = datetime.datetime.utcnow()
    return True


def finish(user_id, book_id):
    """Complete active rows when the user explicitly marks a book read."""
    ub.set_personal_membership(user_id, book_id, "later", False)
    model = ub.ComicHistory
    ub.session.query(model).filter_by(user_id=user_id, book_id=book_id, finished=False).update({
        model.finished: True, model.page: model.total, model.updated_at: datetime.datetime.utcnow(),
        model.visit: new_visit(), model.coverage: None,
    }, synchronize_session=False)


def records(user_id, visible_books, *, resume_only=False, scoped_counts=None):
    """Return only currently visible formats. Legacy dates stay unknown."""
    if not visible_books or user_id is None:
        return []
    result = []
    seen = set()
    model = ub.ComicHistory
    rows = ub.session.query(model).options(defer(model.coverage)).filter_by(user_id=user_id).order_by(
        model.updated_at.desc(), model.visit.desc(), model.book_id)
    bookmarks = ub.session.query(ub.Bookmark).filter(comic_bookmark_filter(user_id)).order_by(ub.Bookmark.id)
    # The gallery supplies page totals for a specific selection. Do not read
    # every bookmark on the account or fetch the same totals again.
    if (resume_only or scoped_counts is not None) and len(visible_books) <= 800:
        rows = rows.filter(model.book_id.in_(list(visible_books)))
        bookmarks = bookmarks.filter(ub.Bookmark.book_id.in_(list(visible_books)))
    for row in rows:
        if row.book_id not in visible_books or row.format not in visible_books[row.book_id]["formats"]:
            continue
        result.append(dict(book_id=row.book_id, format=row.format, page=row.page,
                           total=row.total, when=row.updated_at, finished=row.finished))
        seen.add(row.book_id)

    positions = {}
    for mark in bookmarks:
        if mark.book_id not in visible_books or mark.book_id in seen:
            continue
        fmt = mark.format.lower()
        if fmt in visible_books[mark.book_id]["formats"]:
            positions[mark.book_id] = (fmt, int(mark.bookmark_key) + 1)
    if resume_only:
        # Sidebar counts need neither legacy page totals nor synthetic history.
        if positions:
            finished = completed_ids(user_id)
            result.extend(dict(book_id=key, page=value[1], finished=False)
                          for key, value in positions.items() if key not in finished)
        return result
    if scoped_counts is not None and len(seen) == len(visible_books):
        return result
    if scoped_counts is not None and len(visible_books) == 1:
        finished = completed_ids(user_id, next(iter(visible_books)))
    else:
        finished = completed_ids(user_id)
    for book_id in sorted((finished.keys() & visible_books.keys()) - seen - positions.keys()):
        fmt = next((f for f in FORMATS if f in visible_books[book_id]["formats"]), None)
        if fmt:
            positions[book_id] = (fmt, None)
    ids = list(positions)
    for start in range(0, len(ids), 800):
        batch = ids[start:start + 800]
        counts = scoped_counts if scoped_counts is not None else _page_counts(batch)
        for book_id in batch:
            fmt, page = positions[book_id]
            total = counts.get(book_id)
            if total and page and page > total:
                total = None
            done = book_id in finished
            result.append(dict(book_id=book_id, format=fmt, page=total if done else page,
                               total=total, when=finished.get(book_id), finished=done))
    result.sort(key=lambda row: (row["when"] is not None, row["when"]), reverse=True)
    return result
