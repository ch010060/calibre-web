"""Read P6 results without acquiring a discovery lease or opening an archive."""
import sqlite3

_UNAVAILABLE = (ImportError, OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RuntimeError)


def _safe(path):
    return path and path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1


def _credits(data, book, uid, current):
    row = data['books'].get(str(book))
    if not row:
        return 'missing'
    if not uid or row['uuid'] != uid:
        return 'stale'
    credits = row['credits']
    # Only curated single-credit records mirror raw Calibre labels. Other records
    # may deliberately replace a circle or pen name with its credited artist.
    if row.get('single_credit'):
        if not current:
            return 'unavailable'
        names = [name for _, name in current[2] if name != 'Unknown']
        if names != [label for _, label in credits]:
            return 'stale'
        if not names:
            return 'unsigned'
    if not credits:
        return 'missing'
    for key, _ in credits:
        profile = data['profiles'].get(key)
        if not profile or profile['kind'] != '作者' or book not in profile['books']:
            return 'missing'
    return 'ok'


def collect(directory, discovery, books, *, library=None, edits=None):
    """Use the gallery's merge overlay and the discovery worker's exact source fingerprint."""
    rows = {book: dict(creator='unavailable', discovery='unavailable') for book in books}
    if not rows:
        return rows
    try:
        from scripts.creator_discovery import _inventory
        inventory = _inventory(library.resolve()) if library else {}
    except _UNAVAILABLE:
        inventory = {}

    try:
        from ..creator_directory import edited_catalog, snapshot
        if _safe(directory):
            stat = directory.stat()
            revision = stat.st_dev, stat.st_ino, stat.st_mtime_ns
            if edits and (edits.exists() or edits.is_symlink()):
                if not _safe(edits):
                    raise ValueError('Invalid edit sidecar')
                data = edited_catalog.__wrapped__(directory.resolve(), revision, edits.resolve(), None)
            else:
                data = snapshot(directory.resolve(), revision)
            for book, row in rows.items():
                row['creator'] = _credits(data, book, books[book]['uuid'], inventory.get(book))
    except _UNAVAILABLE:
        pass

    try:
        from scripts.creator_banners import read_only
        if _safe(discovery):
            with read_only(discovery) as db:
                db.execute('BEGIN')
                records = {i: (uid, digest, status) for i, uid, digest, status in db.execute(
                    'SELECT book,uuid,fingerprint,status FROM discovery_books')}
                requested = {}
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rescan_requests'").fetchone():
                    requested = dict(db.execute('SELECT book,uuid FROM rescan_requests'))
            for book, row in rows.items():
                uid = books[book]['uuid']
                if uid and requested.get(book) == uid:
                    row['discovery'] = 'queued'
                elif book not in records:
                    row['discovery'] = 'pending'
                else:
                    saved, digest, status = records[book]
                    if not uid or saved != uid:
                        row['discovery'] = 'stale'
                    elif book in inventory:
                        if (saved, digest) != inventory[book][:2]:
                            row['discovery'] = 'stale'
                        elif status in ('baseline', 'done', 'queued', 'failed'):
                            row['discovery'] = status
    except _UNAVAILABLE:
        pass
    return rows
