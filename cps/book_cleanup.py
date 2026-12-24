"""Account data for removed library books. The caller owns the SQLite transaction.

The application database must be main. Only missing_ids needs a catalog, attached
as catalog and containing the complete Calibre books table (no visibility filter).
"""

from .task_progress import report

BOOK_TABLES = (
    "book_shelf_link", "book_read_link", "bookmark", "archived_book", "downloads",
    "comic_spread", "comic_history", "reading_activity", "home_signal", "personal_shelf",
    "personal_page_favorite", "ai_tag", "kobo_synced_books", "kobo_reading_state",
)
KOBO_CHILDREN = ("kobo_bookmark", "kobo_statistics")
_BATCH_SIZE = 500


def missing_ids(connection):
    """Return positive book IDs referenced by any account but absent from Calibre."""
    links = " UNION ALL ".join("SELECT book_id FROM main." + table for table in BOOK_TABLES)
    sql = """
        SELECT DISTINCT ref.book_id FROM ({}) AS ref
        WHERE typeof(ref.book_id) = 'integer' AND ref.book_id > 0
          AND NOT EXISTS (SELECT 1 FROM catalog.books AS b WHERE b.id = ref.book_id)
    """.format(links)
    return {row[0] for row in connection.execute(sql)}


def _apply(connection, book_ids, delete):
    # Validate the entire iterable before writing, including duplicates of 1
    # such as True that would disappear if converted to a set prematurely.
    unique = set()
    for key in book_ids:
        if type(key) is not int or not 0 < key < 2**63:
            raise ValueError("Invalid book ID")
        unique.add(key)
    ids = sorted(unique)
    # Child rows have no book_id and must be handled before their state.
    counts = dict.fromkeys(KOBO_CHILDREN + BOOK_TABLES, 0)
    command = "DELETE FROM " if delete else "SELECT COUNT(*) FROM "
    for start in range(0, len(ids), _BATCH_SIZE):
        report("cleanup_links" if delete else "scan_links", start, len(ids), "books",
               checked=sum(counts.values()))
        batch = ids[start:start + _BATCH_SIZE]
        predicate = "book_id IN ({})".format(",".join("?" for _ in batch))
        child = "kobo_reading_state_id IN (SELECT id FROM main.kobo_reading_state WHERE " + predicate + ")"
        for table in counts:
            where = child if table in KOBO_CHILDREN else predicate
            cursor = connection.execute(command + "main." + table + " WHERE " + where, batch)
            counts[table] += cursor.rowcount if delete else cursor.fetchone()[0]
    return counts


def count_books(connection, book_ids):
    """Count affected rows per table, across all accounts, without modifying data."""
    return _apply(connection, book_ids, delete=False)


def cleanup_books(connection, book_ids):
    """Remove account links for the supplied IDs; do not touch Calibre or commit."""
    return _apply(connection, book_ids, delete=True)
