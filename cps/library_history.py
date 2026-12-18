"""Remember observed book IDs independently of users and of the current catalog."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3


@contextmanager
def history(app, write=False):
    """Private, disposable records next to app.db. A scan must not create them."""
    app = Path(app).resolve(strict=True)
    path = app.with_name("." + app.name + ".library-history.db")
    if path.is_symlink():
        raise ValueError("history")
    if not path.exists():
        if not write:
            yield None
            return
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            if path.is_symlink():
                raise ValueError("history")
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as db, db:
        if write:
            db.execute("CREATE TABLE IF NOT EXISTS seen (library TEXT, book INTEGER, PRIMARY KEY(library, book))")
        yield db


def snapshots(app, expected):
    """Yield only completed, matching backup catalogs, newest first."""
    from .snapshots import supports_history

    root = Path(app).resolve(strict=True).parent / ".calibre-web-backups"
    if not expected or not root.is_dir() or root.is_symlink():
        return
    for folder in sorted(root.iterdir(), reverse=True):
        if (folder.is_symlink() or folder.name.endswith(".incomplete")
                or any(p.is_symlink() or not p.is_file() for p in (folder / "app.db", folder / "metadata.db"))
                or not supports_history(folder, expected)):
            continue
        try:
            db = sqlite3.connect((folder / "metadata.db").as_uri() + "?mode=ro&immutable=1", uri=True)
        except sqlite3.Error:
            continue
        with closing(db):
            try:
                library = db.execute("SELECT uuid FROM library_id").fetchall()
            except sqlite3.Error:
                continue
            if library == [(expected,)]:
                yield db


def known_ids(app, expected):
    if not expected:
        raise ValueError("library")
    with history(app) as db:
        ids = set() if db is None else {r[0] for r in db.execute("SELECT book FROM seen WHERE library=?", (expected,))}
    for backup in snapshots(app, expected):
        ids.update(r[0] for r in backup.execute("SELECT id FROM books"))
    return ids


def remember_ids(app, expected, ids):
    if not expected:
        raise ValueError("library")
    with history(app, write=True) as db:
        db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", ((expected, key) for key in ids))


def remember_catalog(app, expected, catalog):
    """Preserve only IDs and exact document fingerprints before a snapshot expires."""
    from .meili_sync import _snapshot_digests

    if not expected or catalog.execute("SELECT uuid FROM library_id").fetchall() != [(expected,)]:
        raise ValueError("library")
    digests = _snapshot_digests(catalog)
    with history(app, write=True) as db:
        db.execute("CREATE TABLE IF NOT EXISTS archived (library TEXT, book INTEGER, digest TEXT, "
                   "PRIMARY KEY(library, book, digest))")
        db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", ((expected, key) for key in digests))
        db.executemany("INSERT OR IGNORE INTO archived VALUES (?, ?, ?)",
                       ((expected, key, digest) for key, values in digests.items() for digest in values))
