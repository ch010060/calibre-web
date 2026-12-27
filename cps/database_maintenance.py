"""SQLite maintenance. Never infer deletion from visibility, a format or a missing file."""
import os
import sqlite3
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path

from . import book_cleanup, library_history
from .task_progress import report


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
    try:
        signature = _signature(wal)
    except FileNotFoundError:
        signature = None
    # Opening a checkpointed WAL database read-only can create an empty sidecar.
    return _signature(path), signature if signature and signature[2] else None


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
    label = "copy_app" if target.name == "app.db" else "copy_catalog"
    report(label)

    def progress(_code, _remaining, _total):
        if time.monotonic() > deadline:
            raise MaintenanceError("busy")
        if _total > 0 and 0 <= _remaining <= _total:
            report(label, _total - _remaining, _total, "db_pages")

    with closing(_connect(source)) as src, closing(sqlite3.connect(str(target))) as dest:
        src.backup(dest, pages=256, progress=progress)
        report("verify_db")
        _verify(dest)
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro&immutable=1", uri=True)) as restored:
        _verify(restored)


def backup_pair(app, catalog, expected, kind="manual"):
    """Only publish a complete pair after opening and checking both copies."""
    from . import snapshots

    with snapshots.lock:
        return _publish_pair(app, catalog, expected, kind)


def _publish_pair(app, catalog, expected, kind):
    from . import creator_backup, snapshots

    root = app.parent / ".calibre-web-backups"
    if root.is_symlink():
        raise MaintenanceError("backup")
    root.mkdir(mode=0o700, exist_ok=True)
    if os.name == "posix" and (root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid()):
        raise MaintenanceError("backup")
    label = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:10]
    staging = root / (label + ".incomplete")
    staging.mkdir(mode=0o700)
    creators = creator_backup.stamps(app)
    for source, name in ((app, "app.db"), (catalog, "metadata.db")):
        target = staging / name
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        _copy(source, target)
    with closing(sqlite3.connect((staging / "app.db").as_uri() + "?mode=ro&immutable=1", uri=True)) as restored:
        restored.execute("ATTACH DATABASE ? AS catalog",
                         ((staging / "metadata.db").as_uri() + "?mode=ro&immutable=1",))
        books = _identity(restored, catalog, expected)
    if creator_backup.save(app, staging) != creators:
        raise MaintenanceError("changed")
    snapshots.write_manifest(staging, label, expected, books, kind, creators)
    if creator_backup.stamps(app) != creators:
        raise MaintenanceError("changed")
    staging.rename(root / label)
    return label


def _contents(db, schema, *, raw=False):
    """Stream a logical snapshot, including committed WAL data, independent of page layout."""
    for key in ("user_version", "application_id"):
        yield db.execute(f"PRAGMA {schema}.{key}").fetchone()
    objects = db.execute(f"SELECT type, name, sql FROM {schema}.sqlite_master ORDER BY type, name").fetchall()
    yield objects
    for kind, name, sql in objects:
        if kind != "table" or sql.upper().startswith("CREATE VIRTUAL TABLE"):
            # SQLite stores the actual FTS data in ordinary shadow tables.
            continue
        quoted = '"' + name.replace('"', '""') + '"'
        fields = "*" if "WITHOUT ROWID" in sql.upper() else "_rowid_, *"
        yield name
        for row in db.execute(f"SELECT {fields} FROM {schema}.{quoted} NOT INDEXED"):
            yield row if raw else repr(row)


def _already_saved(connection, app, result=None):
    from . import creator_backup, snapshots

    latest = snapshots.latest_folder(app)
    if latest is None:
        return False
    expected = connection.execute("SELECT config_calibre_uuid FROM main.settings").fetchone()[0]
    try:
        report("verify_db")
        verified = snapshots.verify_pair(app, expected, latest.name)
    except MaintenanceError:
        if result is not None:
            result["backup_previous_invalid"] = True
        return False
    report("compare_db")
    if not creator_backup.unchanged(app, latest, verified["hashes"]):
        return False
    for schema, name in (("main", "app.db"), ("catalog", "metadata.db")):
        path = latest / name
        if path.is_symlink() or not path.is_file():
            return False
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as saved:
                if any(a != b for a, b in zip_longest(_contents(connection, schema), _contents(saved, "main"))):
                    return False
        except (sqlite3.Error, MaintenanceError):
            return False
    if result is not None:
        result["backup_snapshot"] = latest.name
    return True


def maintain(app_path, library_path, expected, action, approved=None):
    """A preview is an in-memory plan. Execution recomputes it under a write reservation."""
    if action not in ("scan", "cleanup", "backup", "daily"):
        raise MaintenanceError("invalid")
    if not app_path or not library_path:
        raise MaintenanceError("library")
    app = Path(app_path).resolve(strict=True)
    catalog = (Path(library_path) / "metadata.db").resolve(strict=True)
    if app.samefile(catalog):
        raise MaintenanceError("library")
    stamp = _catalog_stamp(catalog)
    daily = action == "daily"
    writing = action == "cleanup" or daily
    with closing(_connect(app, write=writing)) as connection, connection:
        connection.execute("ATTACH DATABASE ? AS catalog", (catalog.as_uri() + "?mode=ro",))
        connection.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
        total = _identity(connection, catalog, expected)
        if daily and connection.execute("SELECT schedule_auto_maintenance FROM settings").fetchone() != (1,):
            raise MaintenanceError("disabled")
        report("verify_db")
        _verify(connection)
        _verify(connection, "catalog")
        result = {"books": total}
        ids = set()
        plan = None
        if action != "backup":
            if not total:
                raise MaintenanceError("empty")
            report("scan_links")
            ids = book_cleanup.missing_ids(connection)
            if daily and ids:
                known = library_history.known_ids(app, expected)
                result["unknown"] = len(ids - known)
                ids &= known
            counts = book_cleanup.count_books(connection, ids)
            result.update(missing=len(ids), counts=counts, rows=sum(counts.values()))
            report("scan_links", missing=len(ids), checked=result["rows"], unknown=result.get("unknown", 0))
            plan = (expected, stamp, total, frozenset(ids), counts)
            if action == "cleanup" and (not ids or approved != plan):
                raise MaintenanceError("changed")
        if action in ("backup", "cleanup") or (daily and (ids or not _already_saved(connection, app, result))):
            kind = "cleanup" if writing and ids else "daily" if daily else "manual"
            result["backup"] = backup_pair(app, catalog, expected, kind)
        if daily:
            if "backup" in result:
                result["backup_snapshot"] = result["backup"]
            result["backup_status"] = "created" if "backup" in result else "verified_unchanged"
            result["backup_verified_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if writing and ids:
            removed = book_cleanup.cleanup_books(connection, ids)
            if removed != counts or len(book_cleanup.missing_ids(connection)) != result.get("unknown", 0):
                raise MaintenanceError("changed")
            _verify(connection)
            report("cleanup_links", len(ids), len(ids), "books", removed=result["rows"])
        if _catalog_stamp(catalog) != stamp or _identity(connection, catalog, expected) != total:
            raise MaintenanceError("changed")
        return result, plan
