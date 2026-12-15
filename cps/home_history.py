"""Keep comic read-throughs in the same transaction as the reader bookmark."""
import datetime
import time

from . import ub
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
    return dict(visit=visit, sequence=sequence, page=page, total=total,
                finished=page == total or form["finished"] == "1")


def save(user_id, book_id, fmt, state):
    """Called after the bookmark DELETE has acquired SQLite's writer lock."""
    model = ub.ComicHistory
    key = dict(user_id=user_id, book_id=book_id, format=fmt)
    row = ub.session.query(model).filter_by(**key).order_by(model.visit.desc()).first()
    if row and (state["visit"], state["sequence"]) <= (row.visit, row.sequence):
        return False
    if row is None:
        # Preserve a legacy completion on first re-read. No invented date.
        if not state["finished"] and ub.session.query(ub.ReadBook.id).filter_by(
                user_id=user_id, book_id=book_id, read_status=ub.ReadBook.STATUS_FINISHED).first():
            ub.session.add(model(**key, visit=0, sequence=0, finished=True,
                                 page=state["total"], total=state["total"]))
    elif row.finished and (row.visit == state["visit"] or state["finished"]):
        # Revisiting the last spread or moving back within the same finished
        # visit does not create a new read-through or change its finish date.
        row.visit, row.sequence = state["visit"], state["sequence"]
        return True
    if row is None or row.finished:
        row = model(**key)
        ub.session.add(row)
    row.visit, row.sequence = state["visit"], state["sequence"]
    row.finished = state["finished"]
    row.total = state["total"]
    row.page = row.total if row.finished else state["page"]
    row.updated_at = datetime.datetime.utcnow()
    return True


def finish(user_id, book_id):
    """Complete active rows when the user explicitly marks a book read."""
    model = ub.ComicHistory
    ub.session.query(model).filter_by(user_id=user_id, book_id=book_id, finished=False).update({
        model.finished: True, model.page: model.total, model.updated_at: datetime.datetime.utcnow(),
        model.visit: new_visit(),
    }, synchronize_session=False)


def records(user_id, visible_books):
    """Return only currently visible formats. Legacy dates stay unknown."""
    if not visible_books or user_id is None:
        return []
    result = []
    seen = set()
    model = ub.ComicHistory
    rows = ub.session.query(model).filter_by(user_id=user_id).order_by(
        model.updated_at.desc(), model.visit.desc(), model.book_id)
    for row in rows:
        if row.book_id not in visible_books or row.format not in visible_books[row.book_id]["formats"]:
            continue
        result.append(dict(book_id=row.book_id, format=row.format, page=row.page,
                           total=row.total, when=row.updated_at, finished=row.finished))
        seen.add(row.book_id)

    finished = {book_id for book_id, in ub.session.query(ub.ReadBook.book_id).filter_by(
        user_id=user_id, read_status=ub.ReadBook.STATUS_FINISHED)}
    positions = {}
    bookmarks = ub.session.query(ub.Bookmark).filter(comic_bookmark_filter(user_id)).order_by(ub.Bookmark.id)
    for mark in bookmarks:
        if mark.book_id not in visible_books or mark.book_id in seen:
            continue
        fmt = mark.format.lower()
        if fmt in visible_books[mark.book_id]["formats"]:
            positions[mark.book_id] = (fmt, int(mark.bookmark_key) + 1)
    for book_id in sorted(finished.intersection(visible_books) - seen - positions.keys()):
        fmt = next((f for f in FORMATS if f in visible_books[book_id]["formats"]), None)
        if fmt:
            positions[book_id] = (fmt, None)
    ids = list(positions)
    for start in range(0, len(ids), 800):
        batch = ids[start:start + 800]
        counts = _page_counts(batch)
        for book_id in batch:
            fmt, page = positions[book_id]
            total = counts.get(book_id)
            if total and page and page > total:
                total = None
            done = book_id in finished
            result.append(dict(book_id=book_id, format=fmt, page=total if done else page,
                               total=total, when=None, finished=done))
    return result
