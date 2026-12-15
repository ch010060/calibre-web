"""SQLite maintenance. Never infer deletion from visibility, a format or a missing file."""
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from . import book_cleanup


class MaintenanceError(Exception):
    """A safe, translatable error code for the administration panel."""


def _connect(path, write=False):
    # Never create an empty source when an external volume is unavailable.
    mode = "rw" if write else "ro"
    return sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=5)


def _signature(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _catalog_stamp(path):
    wal = Path(str(path) + "-wal")
    return _signature(path), _signature(wal) if wal.exists() else None


def _verify(connection, schema="main"):
    if connection.execute("PRAGMA " + schema + ".integrity_check").fetchone() != ("ok",):
        raise MaintenanceError("integrity")


def _identity(connection, catalog, expected):
    settings = connection.execute(
        "SELECT config_calibre_dir, config_calibre_uuid FROM main.settings").fetchall()
    library = connection.execute("SELECT uuid FROM catalog.library_id").fetchall()
    if (not expected or library != [(expected,)] or len(settings) != 1 or settings[0][1] != expected
            or not settings[0][0] or Path(settings[0][0]).resolve() != catalog.parent):
        raise MaintenanceError("library")
    return connection.execute("SELECT count(*) FROM catalog.books").fetchone()[0]


def _copy(source, target):
    # Use SQLite's backup API so that committed WAL pages are included.
    deadline = time.monotonic() + 120

    def progress(_code, _remaining, _total):
        if time.monotonic() > deadline:
            raise MaintenanceError("busy")

    with closing(_connect(source)) as src, closing(sqlite3.connect(str(target))) as dest:
        src.backup(dest, pages=256, progress=progress)
        _verify(dest)
    with closing(_connect(target)) as restored:
        _verify(restored)


def backup_pair(app, catalog, expected):
    """Only publish a complete pair after opening and checking both copies."""
    root = app.parent / ".calibre-web-backups"
    if root.is_symlink():
        raise MaintenanceError("backup")
    root.mkdir(mode=0o700, exist_ok=True)
    if os.name == "posix" and (root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid()):
        raise MaintenanceError("backup")
    label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:10]
    staging = root / (label + ".incomplete")
    staging.mkdir(mode=0o700)
    for source, name in ((app, "app.db"), (catalog, "metadata.db")):
        target = staging / name
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        _copy(source, target)
    with closing(_connect(staging / "app.db")) as restored:
        restored.execute("ATTACH DATABASE ? AS catalog", ((staging / "metadata.db").as_uri() + "?mode=ro",))
        _identity(restored, catalog, expected)
    staging.rename(root / label)
    return label


def maintain(app_path, library_path, expected, action, approved=None):
    """A preview is an in-memory plan. Execution recomputes it under a write reservation."""
    if action not in ("scan", "cleanup", "backup"):
        raise MaintenanceError("invalid")
    if not app_path or not library_path:
        raise MaintenanceError("library")
    app = Path(app_path).resolve(strict=True)
    catalog = (Path(library_path) / "metadata.db").resolve(strict=True)
    if app.samefile(catalog):
        raise MaintenanceError("library")
    stamp = _catalog_stamp(catalog)
    writing = action == "cleanup"
    with closing(_connect(app, write=writing)) as connection, connection:
        connection.execute("ATTACH DATABASE ? AS catalog", (catalog.as_uri() + "?mode=ro",))
        connection.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
        total = _identity(connection, catalog, expected)
        _verify(connection)
        _verify(connection, "catalog")
        result = {"books": total}
        plan = None
        if action != "backup":
            if not total:
                raise MaintenanceError("empty")
            ids = book_cleanup.missing_ids(connection)
            counts = book_cleanup.count_books(connection, ids)
            result.update(missing=len(ids), counts=counts, rows=sum(counts.values()))
            plan = (expected, stamp, total, frozenset(ids), counts)
            if writing and (not ids or approved != plan):
                raise MaintenanceError("changed")
        if action in ("backup", "cleanup"):
            result["backup"] = backup_pair(app, catalog, expected)
        if writing:
            removed = book_cleanup.cleanup_books(connection, ids)
            if removed != counts or book_cleanup.missing_ids(connection):
                raise MaintenanceError("changed")
            _verify(connection)
        if _catalog_stamp(catalog) != stamp or _identity(connection, catalog, expected) != total:
            raise MaintenanceError("changed")
        return result, plan
