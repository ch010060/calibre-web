"""Manage whole, verified database pairs. All paths are derived server-side."""
import hashlib
import json
import os
import re
import sqlite3
import stat
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock

from . import creator_backup, database_maintenance as dbm, library_history
from .task_progress import report

lock = RLock()
_LABEL = re.compile(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{10}")
_PAIR = ("app.db", "metadata.db")
_INFO = "snapshot.json"
_FILES = frozenset((*_PAIR, _INFO))
_KINDS = ("manual", "daily", "cleanup", "restore", "legacy")


def _date(label):
    if isinstance(label, str) and _LABEL.fullmatch(label):
        try:
            return datetime.strptime(label[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    raise dbm.MaintenanceError("invalid")


def _root(app):
    root = Path(app).resolve().parent / ".calibre-web-backups"
    if root.is_symlink() or (root.exists() and (not root.is_dir() or (
            os.name == "posix" and (root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid())))):
        raise dbm.MaintenanceError("backup")
    return root


def _regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise dbm.MaintenanceError("backup")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def snapshot_folder(app, label):
    _date(label)
    folder = _root(app) / label
    if folder.is_symlink() or not folder.is_dir():
        raise dbm.MaintenanceError("backup")
    return folder


def _folders(app):
    root = _root(app)
    if not root.exists():
        return []

    def order(p):
        # Changing a pin updates the directory timestamp, not the database files.
        try:
            modified = (p / "app.db").lstat().st_mtime_ns
        except OSError:
            modified = 0
        return p.name[:16], modified, p.name

    folders = []
    for path in root.iterdir():
        if not _LABEL.fullmatch(path.name) or path.is_symlink() or not path.is_dir():
            continue
        try:
            _date(path.name)
        except dbm.MaintenanceError:
            continue
        folders.append(path)
    return sorted(folders, key=order, reverse=True)


def latest_folder(app):
    return next(iter(_folders(app)), None)


def _sha(path, *, total_bytes=None):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
            if total_bytes:
                report("hash_file", stream.tell(), total_bytes, "bytes")
    return digest.hexdigest()


def _store(folder, data):
    temp = folder / ("." + uuid.uuid4().hex + ".incomplete")
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(folder / _INFO)


def write_manifest(folder, label, expected, books, kind, creators=()):
    if kind not in _KINDS:
        raise dbm.MaintenanceError("invalid")
    files = {name: _regular(folder / name) for name in (*_PAIR, *creators)}
    _store(folder, dict(version=2 if creators else 1, id=label, library=expected, kind=kind, books=books,
                        pinned=False, files=files, hashes={n: _sha(folder / n, total_bytes=f[2])
                                                           for n, f in files.items()}))


def _manifest(folder, expected):
    path = folder / _INFO
    try:
        size = _regular(path)[2]
    except FileNotFoundError:
        return None
    if size > 8192:
        raise dbm.MaintenanceError("backup")
    data = json.loads(path.read_bytes())
    if (not isinstance(data, dict)
            or set(data) != {"version", "id", "library", "kind", "books", "pinned", "files", "hashes"}
            or data.get("version") not in (1, 2) or data.get("id") != folder.name
            or data.get("library") != expected or data.get("kind") not in _KINDS
            or type(data.get("pinned")) is not bool or type(data.get("books")) is not int or data["books"] < 0
            or not isinstance(data.get("files"), dict) or not isinstance(data.get("hashes"), dict)
            or data["files"].keys() != data["hashes"].keys()
            or not set(_PAIR) <= data["files"].keys() <= set(_PAIR) | creator_backup.NAMES
            or (data["version"] == 1) != (len(data["files"]) == len(_PAIR))
            or set(creator_backup.PRIMARY) <= data["files"].keys()
            or any(not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h) for h in data["hashes"].values())
            or any(not isinstance(s, list) or len(s) != 4 or any(type(n) is not int for n in s)
                   for s in data["files"].values())):
        raise dbm.MaintenanceError("integrity")
    return data


def _inspect(folder, expected, verify):
    row = dict(id=folder.name, created=_date(folder.name).isoformat(), kind="legacy", pinned=False,
               books=None, bytes=0, protected=False, expires=False, valid=None)
    try:
        if not expected or folder.is_symlink():
            raise dbm.MaintenanceError("library")
        data = _manifest(folder, expected)
        names = tuple(data["files"]) if data else _PAIR
        extra = {p.name for p in folder.iterdir()} - set(names) - {_INFO}
        if extra & creator_backup.NAMES:
            raise dbm.MaintenanceError("integrity")
        row["protected"] = bool(extra)
        for name in extra:
            # Historical read-only checks could leave a shared index and an empty WAL.
            # Never ignore a pending journal or allow automatic cleanup of sidecars.
            if name.startswith(names):
                size = _regular(folder / name)[2]
                if not (name.endswith("-shm") or (name.endswith("-wal") and not size)):
                    raise dbm.MaintenanceError("backup")
        files = {name: list(_regular(folder / name)) for name in names}
        row["bytes"] = sum(f[2] for f in files.values())
        creators = sorted(creator_backup.NAMES.intersection(names))
        row.update(creator_count=len(creators), creator_files=creators,
                   creator_bytes=sum(files[n][2] for n in creators))
        if data:
            row.update(kind=data["kind"], books=data["books"], pinned=data["pinned"])
            if data["files"] == files:
                row["valid"] = True
        if verify:
            hashes = {name: _sha(folder / name) for name in names}
            if data and hashes != data["hashes"]:
                raise dbm.MaintenanceError("integrity")
            with closing(_open(folder / "app.db")) as db:
                dbm._verify(db)
                users = db.execute("SELECT config_calibre_uuid FROM settings").fetchall()
            with closing(_open(folder / "metadata.db")) as db:
                dbm._verify(db)
                library = db.execute("SELECT uuid FROM library_id").fetchall()
                books = db.execute("SELECT count(*) FROM books").fetchone()[0]
            if users != [(expected,)] or library != users:
                raise dbm.MaintenanceError("library")
            if data and books != data["books"]:
                raise dbm.MaintenanceError("integrity")
            for name in creators:
                with closing(_open(folder / name)) as db:
                    dbm._verify(db)
            if files != {name: list(_regular(folder / name)) for name in names}:
                raise dbm.MaintenanceError("changed")
            row.update(books=books, valid=True, hashes=hashes, files=files)
        if row["books"] == 0:
            # An empty catalog cannot be restored and must not displace a usable pair.
            row["protected"] = True
    except (OSError, ValueError, RecursionError, sqlite3.Error, dbm.MaintenanceError) as exc:
        if verify:
            if isinstance(exc, dbm.MaintenanceError):
                raise
            raise dbm.MaintenanceError("integrity") from exc
        row.update(valid=False, protected=True)
    return row


def _open(path):
    return sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)


def verify_pair(app, expected, label):
    with lock:
        return _inspect(snapshot_folder(app, label), expected, True)


def supports_history(folder, expected):
    """Ignore edits to managed pairs. Historical copies may predate the manifest."""
    path = folder / _INFO
    if not path.is_symlink() and not path.exists():
        return True
    try:
        return _inspect(folder, expected, False)["valid"] is True
    except dbm.MaintenanceError:
        return False


def set_pin(app, expected, label, pinned):
    if type(pinned) is not bool:
        raise dbm.MaintenanceError("invalid")
    with lock:
        folder = snapshot_folder(app, label)
        row = _inspect(folder, expected, True)
        _store(folder, dict(version=2 if row["creator_count"] else 1, library=expected, id=label,
                            kind=row["kind"], books=row["books"],
                            pinned=pinned, files=row["files"], hashes=row["hashes"]))


def _retention(rows, now):
    """Union of calendar buckets in the server's local time, newest first."""
    today = now.astimezone().date()
    seen = set()
    count = 0
    for row in rows:
        if not row["valid"] or row["protected"]:
            continue
        count += 1
        created = _date(row["id"])
        date = created.astimezone().date()
        day = (today - date).days
        week = (day + date.weekday() - today.weekday()) // 7
        month = (today.year - date.year) * 12 + today.month - date.month
        buckets = {(limit, age) for limit, age in ((14, day), (8, week), (12, month)) if 0 <= age < limit}
        keep = (row["pinned"] or count <= 5 or created > now or buckets - seen
                or (row["kind"] != "daily" and now - created < timedelta(days=30)))
        row["expires"] = not keep
        seen.update(buckets)
    return rows


def list_snapshots(app, expected):
    with lock:
        rows = [_inspect(folder, expected, False) for folder in _folders(app)]
        current = sorted(creator_backup.paths(Path(app).resolve()))
        for row in rows:
            row["creator_match"] = row.get("creator_files") == current
        return _retention(rows, datetime.now(timezone.utc))


def _retire(app, expected, row):
    folder = snapshot_folder(app, row["id"])
    directory = folder.lstat()
    signature = _regular(folder / _INFO)
    data = _manifest(folder, expected)
    managed = _FILES.union(row["creator_files"])

    def unchanged(path):
        return (not path.is_symlink() and {p.name for p in path.iterdir()} == managed
                and signature == _regular(path / _INFO)
                and row["files"] == {name: list(_regular(path / name)) for name in row["files"]})

    if (not data or data["pinned"] or row["hashes"] != data["hashes"]
            or row["kind"] != data["kind"] or not unchanged(folder)):
        raise dbm.MaintenanceError("changed")
    # Commit historical evidence before making a pair unavailable, even if
    # the corresponding documents no longer exist in the current search index.
    with closing(_open(folder / "metadata.db")) as catalog:
        library_history.remember_catalog(app, expected, catalog)
    if not unchanged(folder):
        raise dbm.MaintenanceError("changed")
    retiring = folder.with_name(folder.name + "." + uuid.uuid4().hex + ".incomplete")
    folder.rename(retiring)
    try:
        if not unchanged(retiring):
            raise dbm.MaintenanceError("changed")
    except (OSError, dbm.MaintenanceError):
        if not folder.exists():
            retiring.rename(folder)
        raise
    if os.name == "posix":
        # Anchor all unlinks in the same directory even if the path is replaced.
        fd = os.open(retiring, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(directory, os.fstat(fd)):
                raise dbm.MaintenanceError("changed")
            for name in managed:
                os.unlink(name, dir_fd=fd)
        finally:
            os.close(fd)
    else:
        for name in managed:
            (retiring / name).unlink()
    retiring.rmdir()


def prune(app, expected):
    """A history or verification failure must never make a damaged copy count toward the floor."""
    from . import snapshot_restore

    with lock:
        result = dict(removed=0, bytes=0)
        job = snapshot_restore.last_result(app)
        if job and job["status"] == "pending":
            result["skipped"] = True
            return result
        rows = []
        folders = _folders(app)
        invalid = 0
        for index, folder in enumerate(folders):
            report("snapshots", index, len(folders), "snapshots", failed=invalid)
            try:
                row = _inspect(folder, expected, True)
            except dbm.MaintenanceError:
                invalid += 1
                continue
            if row["protected"]:
                continue
            if not (folder / _INFO).exists():
                _store(folder, dict(version=1, library=expected, id=folder.name, kind="legacy", books=row["books"],
                                    pinned=False, files=row["files"], hashes=row["hashes"]))
            rows.append(row)
        candidates = _retention(rows, datetime.now(timezone.utc))
        expired = sum(row["expires"] for row in candidates)
        for row in candidates:
            if row["expires"]:
                report("expire", result["removed"], expired, "snapshots", checked=len(folders), failed=invalid)
                _retire(app, expected, row)
                result["removed"] += 1
                result["bytes"] += row["bytes"]
        report("snapshots", checked=len(folders), removed=result["removed"], failed=invalid)
        return result
