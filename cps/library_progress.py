"""Read the visible books' comic positions without opening archive or cache files."""

from sqlalchemy import Integer, and_, cast, false, func

from . import ub


def comic_bookmark_filter(user_id):
    """Use the same zero-based reader positions for list filters and progress."""
    if user_id is None:
        return false()
    key = ub.Bookmark.bookmark_key
    return and_(
        ub.Bookmark.user_id == user_id,
        ub.Bookmark.book_id.isnot(None),
        ub.Bookmark.format.in_(("CBZ", "CBR", "CBT")),
        # A comic can save the cover (0) just by opening the reader. Other
        # formats can store non-numeric positions, e.g. EPUB location strings.
        func.length(key).between(1, 9),
        ~key.op("GLOB")("*[^0-9]*"),
        cast(key, Integer) > 0,
    )


def _page_counts(book_ids):
    # Calibre builds the custom column mappings during DB initialization.
    from . import calibre_db, db

    if not book_ids:
        return {}
    column_id = (calibre_db.session.query(db.CustomColumns.id)
                 .filter(db.CustomColumns.datatype == "int",
                         db.CustomColumns.mark_for_delete == false(),
                         db.CustomColumns.label.collate("NOCASE").in_(("pages", "頁數")))
                 .order_by(db.CustomColumns.id).first())
    column = db.cc_classes.get(column_id[0]) if column_id else None
    if column is None:
        return {}
    return dict(calibre_db.session.query(column.book, column.value)
                .filter(column.book.in_(book_ids), column.value > 0).all())


def library_progress(entries, user_id):
    """Return only in-progress rows. A completed read status wins over a bookmark."""
    statuses = {entry.Books.id: entry[2] for entry in entries
                if entry[2] != ub.ReadBook.STATUS_FINISHED}
    if not statuses:
        return {}
    pages = {}
    if user_id is not None:
        # set_bookmark replaces a row on every save. For multiple comic
        # formats on one book, prefer the most recently inserted position.
        positions = (ub.session.query(ub.Bookmark.book_id, cast(ub.Bookmark.bookmark_key, Integer))
                     .filter(comic_bookmark_filter(user_id), ub.Bookmark.book_id.in_(statuses))
                     .order_by(ub.Bookmark.id))
        pages = {book_id: position + 1 for book_id, position in positions}
    totals = _page_counts(list(pages))
    result = {}
    for book_id, status in statuses.items():
        page = pages.get(book_id)
        if not page and status != ub.ReadBook.STATUS_IN_PROGRESS:
            continue
        total = totals.get(book_id)
        percent = None
        if total and page <= total:
            percent = min(99, max(1, round(page * 100 / total)))
        else:
            # Missing or stale custom metadata must not fabricate a percentage.
            total = None
        result[book_id] = dict(page=page, total=total, percent=percent)
    return result
