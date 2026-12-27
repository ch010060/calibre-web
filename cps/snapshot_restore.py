"""Offline database restore. Only the one-shot restart ticket can arm a pending job."""
from contextlib import closing, contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import stat
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time
from types import SimpleNamespace

from . import creator_backup, database_maintenance as dbm, snapshots
from .database_maintenance import MaintenanceError


_NAMES = ("app.db", "metadata.db")


def _state_path(app):
    app = Path(app)
    return app.with_name("." + app.name + ".restore.json")


def _read(app):
    path = _state_path(app)
    if path.is_symlink():
        raise MaintenanceError("library")
    if not path.exists():
        return None
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384:
        raise MaintenanceError("integrity")
    return json.loads(path.read_text(encoding="utf-8"))


def _write(app, job):
    """Persist the intent on the app volume before either live database changes."""
    path = _state_path(app)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        json.dump(job, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _finish(app, job, error=None):
    done = dict(id=job["id"], status="error" if error else "success", backup=job.get("backup"),
                skipped=job.get("skipped", 0))
    if error:
        done["error"] = error
    _write(app, done)


def last_result(app):
    with snapshots.lock:
        job = _read(app)
        if job and job["status"] in ("pending", "publishing"):
            return dict(status="pending", id=job["id"], skipped=job["skipped"], backup=job.get("backup"))
        return job


def cancel_pending(app):
    with snapshots.lock:
        job = _read(app)
        if job and job["status"] == "pending":
            _finish(app, job, "cancelled")


def _paths(app, library):
    paths = Path(app).absolute(), (Path(library) / "metadata.db").absolute()
    for path in paths:
        if (path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1
                or any(Path(str(path) + suffix).is_symlink() for suffix in ("-wal", "-shm", "-journal"))):
            raise MaintenanceError("library")
    if paths[0].samefile(paths[1]):
        raise MaintenanceError("library")
    return paths


def _digest(db, creator=False):
    # File timestamps and WAL checkpoints can change during shutdown without a data change.
    digest = hashlib.sha256()
    for row in dbm._contents(db, "main", raw=creator):
        if creator and isinstance(row, tuple):
            # Keep large portraits out of repr(). SQLite scalar columns cannot contain tuples.
            row = tuple(("blob", hashlib.sha256(v).digest()) if isinstance(v, bytes) else v for v in row)
        digest.update(repr(row).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _copy_paths(folder, names):
    return tuple(folder / name for name in (*_NAMES, *names))


def _destinations(app, library, names):
    live = creator_backup.paths(app)
    if sorted(live) != names:
        raise MaintenanceError("creator_mismatch")
    paths = (*_paths(app, library), *(live[k] for k in names))
    if len(set(paths)) != len(paths):
        raise MaintenanceError("library")
    return paths


def _catalog(db):
    books = {bid: (uid, path) for bid, uid, path in db.execute("SELECT id,uuid,path FROM books")}
    formats = {(bid, fmt): name for bid, fmt, name in db.execute("SELECT book,format,name FROM data")}
    if (not all(uid for uid, _ in books.values())
            or len(formats) != db.execute("SELECT count(*) FROM data").fetchone()[0]):
        raise MaintenanceError("conflict")
    return books, formats


def _missing(root, books, formats):
    missing = 0
    for (key, fmt), name in formats.items():
        if key not in books:
            raise MaintenanceError("conflict")
        path = root / books[key][1] / (name + "." + fmt.lower())
        try:
            if (root not in path.parents or path.resolve(strict=True) != path
                    or not path.is_file() or not path.stat().st_size):
                missing += 1
        except FileNotFoundError:
            missing += 1
    return missing


def _inspect(app, library, expected, label):
    app, catalog = _paths(app, library)
    pair = snapshots.verify_pair(app, expected, label)
    folder = snapshots.snapshot_folder(app, label)
    with closing(dbm._connect(app)) as account, closing(dbm._connect(catalog)) as current, \
            closing(snapshots._open(folder / "app.db")) as saved_account, \
            closing(snapshots._open(folder / "metadata.db")) as old:
        account.execute("BEGIN")
        current.execute("BEGIN")
        settings = account.execute("SELECT config_calibre_dir, config_calibre_uuid FROM settings").fetchall()
        saved_path = saved_account.execute("SELECT config_calibre_dir FROM settings").fetchone()[0]
        if (not expected or len(settings) != 1 or settings[0][1] != expected or not settings[0][0]
                or Path(settings[0][0]).resolve() != catalog.parent
                or current.execute("SELECT uuid FROM library_id").fetchall() != [(expected,)]):
            raise MaintenanceError("library")
        books, formats = _catalog(current)
        saved, previous = _catalog(old)
        skipped = saved.keys() - books.keys()
        added = books.keys() - saved.keys()
        common = books.keys() & saved.keys()
        missing = _missing(catalog.parent, books, formats)
        reason = ""
        if not books or not saved:
            reason = "empty"
        elif added:
            reason = "added"
        elif (any(books[key][0] != saved[key][0] for key in common)
              or any(key in common for key, _ in formats.keys() ^ previous.keys())):
            reason = "conflict"
        elif missing:
            reason = "files"
        elif (not saved_path or Path(saved_path).resolve() != catalog.parent or
              current.execute("PRAGMA user_version").fetchone() != old.execute("PRAGMA user_version").fetchone()):
            reason = "incompatible"
        names = pair["creator_files"]
        live = creator_backup.paths(app)
        hashes = [_digest(account), _digest(current)]
        if sorted(live) != names:
            reason = reason or "creator_mismatch"
        elif not reason:
            for name in names:
                with closing(dbm._connect(live[name])) as db:
                    db.execute("BEGIN")
                    hashes.append(_digest(db, creator=True))
        identity = [label, expected, str(app), str(catalog), pair["hashes"], hashes]
        if live:
            identity.append({name: str(path) for name, path in live.items()})
        fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        result = dict(books=len(saved), current=len(books), skipped=len(skipped), added=len(added),
                      creator_count=len(names),
                      missing_files=missing, ready=not reason, reason=reason, fingerprint=fingerprint)
        return result, hashes, skipped, books, formats, pair["hashes"]


def preview(app, library, expected, label):
    with snapshots.lock:
        return _inspect(app, library, expected, label)[0]


def queue_restore(app, library, expected, label, fingerprint):
    with snapshots.lock:
        job = _read(app)
        if job and job["status"] in ("pending", "publishing"):
            raise MaintenanceError("busy")
        report = preview(app, library, expected, label)
        if not report["ready"] or report["fingerprint"] != fingerprint:
            raise MaintenanceError(report["reason"] or "changed")
        ticket = secrets.token_hex(32)
        _write(app, dict(status="pending", id=label, skipped=report["skipped"], library=str(library),
                         expected=expected, fingerprint=fingerprint, deadline=time.time() + 600,
                         ticket=hashlib.sha256(ticket.encode()).hexdigest()))
        return ticket


def _stage(folder, paths, job, skipped, books, formats, expected_hashes):
    from . import calibre_db, config_sql
    from .snapshot_filter import filter_deleted

    names = job["creators"]
    staged = _copy_paths(folder, names)
    source = snapshots.snapshot_folder(paths[0], job["id"])
    for src, dst in zip(_copy_paths(source, names), staged):
        # Only a verified, standalone snapshot can be staged as raw bytes.
        # Check the private copies before running any of their SQL triggers.
        snapshots._regular(src)
        shutil.copyfile(src, dst)
        if snapshots._sha(dst) != expected_hashes[src.name]:
            raise MaintenanceError("changed")
    with closing(dbm._connect(paths[0])) as live:
        automatic = live.execute("SELECT schedule_auto_maintenance FROM settings").fetchone()[0]
    filter_deleted(*staged[:2], skipped, auto_maintenance=bool(automatic))
    # A path update can fire Calibre's sort trigger before the ORM has loaded settings.
    with closing(dbm._connect(staged[0])) as account:
        pattern = config_sql._Settings.config_title_regex.default.arg
        if any(col[1] == "config_title_regex" for col in account.execute("PRAGMA table_info(settings)")):
            pattern = account.execute("SELECT config_title_regex FROM settings").fetchone()[0] or pattern
    # An external rename preserves the book UUID. Keep the current archive location.
    with closing(dbm._connect(staged[1], write=True)) as db, db:
        calibre_db.update_title_sort(SimpleNamespace(config_title_regex=pattern), conn=db)
        db.executemany("UPDATE books SET path=? WHERE id=? AND path<>?",
                       ((path, key, path) for key, (_, path) in books.items()))
        db.executemany("UPDATE data SET name=? WHERE book=? AND format=? AND name<>?",
                       ((name, key, fmt, name) for (key, fmt), name in formats.items()))
        if _catalog(db) != (books, formats):
            raise MaintenanceError("conflict")
    with closing(dbm._connect(staged[0])) as db:
        db.execute("ATTACH DATABASE ? AS catalog", (staged[1].as_uri() + "?mode=ro",))
        dbm._identity(db, paths[1], job["expected"])
    return staged


@contextmanager
def _exclusive(paths):
    # SQLite's exclusive locking mode retains the lock between transactions,
    # including while the backup API commits individual destinations in WAL mode.
    with ExitStack() as stack:
        dest = [stack.enter_context(closing(dbm._connect(p, write=True))) for p in paths]
        for db in dest:
            db.execute("PRAGMA busy_timeout=1000")
            db.execute("PRAGMA synchronous=FULL")
            if db.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone() != ("exclusive",):
                raise MaintenanceError("busy")
            db.execute("BEGIN EXCLUSIVE")
            db.commit()
        yield dest


def _publish(source, target):
    with closing(snapshots._open(source)) as src:
        src.backup(target)
    dbm._verify(target)


def _hashes(paths):
    # These are closed standalone copies. Even mode=ro can create WAL sidecars
    # and make the guard fail the next startup's snapshot verification.
    hashes = []
    for index, path in enumerate(paths):
        wal = Path(str(path) + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise MaintenanceError("integrity")
        with closing(snapshots._open(path)) as db:
            dbm._verify(db)
            hashes.append(_digest(db, creator=index >= 2))
    return hashes


def _rollback(app, job, targets):
    """Do not boot with mixed versions, or overwrite a third-party edit after a crash."""
    guard = snapshots.verify_pair(app, job["expected"], job["backup"])
    names = job.get("creators", [])
    if guard["creator_files"] != names:
        raise MaintenanceError("rollback")
    old = _copy_paths(snapshots.snapshot_folder(app, job["backup"]), names)
    actual = [_digest(db, creator=i >= 2) for i, db in enumerate(targets)]
    if (len(actual) != len(job["after"]) or _hashes(old) != job["before"] or
            any(value not in (a, b) for value, a, b in zip(actual, job["before"], job["after"]))):
        raise MaintenanceError("rollback")
    for i, (db, source, value, expected) in enumerate(zip(targets, old, actual, job["before"])):
        if value != expected:
            _publish(source, db)
        if _digest(db, creator=i >= 2) != expected:
            raise MaintenanceError("rollback")


def _restore(app, job):
    library, expected, label = job["library"], job["expected"], job["id"]
    report, before, skipped, books, formats, hashes = _inspect(app, library, expected, label)
    if not report["ready"] or report["fingerprint"] != job["fingerprint"]:
        raise MaintenanceError(report["reason"] or "changed")
    names = job["creators"] = sorted(hashes.keys() - set(_NAMES))
    paths = _destinations(app, library, names)
    with TemporaryDirectory(dir=app.parent) as work:
        staged = _stage(Path(work), paths, job, skipped, books, formats, hashes)
        after = _hashes(staged)
        job["backup"] = dbm.backup_pair(*paths[:2], expected, kind="restore")
        guard = _copy_paths(snapshots.snapshot_folder(app, job["backup"]), names)
        if _hashes(guard) != before or paths != _destinations(app, library, names):
            raise MaintenanceError("changed")
        with _exclusive(paths) as targets:
            if ([_digest(db, creator=i >= 2) for i, db in enumerate(targets)] != before
                    or _missing(paths[1].parent, books, formats)):
                raise MaintenanceError("changed")
            job.update(status="publishing", before=before, after=after,
                       creator_paths=[str(p) for p in paths[2:]])
            _write(app, job)
            try:
                for i, (db, source, checksum) in enumerate(zip(targets, staged, after)):
                    if i >= 2 and before[i] == checksum:
                        continue
                    _publish(source, db)
                    if _digest(db, creator=i >= 2) != checksum:
                        raise MaintenanceError("integrity")
                _finish(app, job)
            except Exception:
                _rollback(app, job, targets)
                _finish(app, job, "rollback")


def recover(app, ticket=None):
    """Before ORM initialization, consume an armed request or recover an interrupted write."""
    with snapshots.lock:
        app = Path(app).absolute()
        job = _read(app)
        if not job or job["status"] not in ("pending", "publishing"):
            return
        if job["status"] == "publishing":
            paths = _destinations(app, job["library"], job.get("creators", []))
            if [str(p) for p in paths[2:]] != job.get("creator_paths", []):
                raise MaintenanceError("creator_mismatch")
            with _exclusive(paths) as targets:
                _rollback(app, job, targets)
                _finish(app, job, "interrupted")
            return
        if (not ticket or time.time() > job["deadline"] or not secrets.compare_digest(
                job["ticket"], hashlib.sha256(ticket.encode()).hexdigest())):
            _finish(app, job, "cancelled")
            return
        try:
            _restore(app, job)
        except Exception as exc:
            if job["status"] == "publishing":
                # Preserve the intent for the next boot if even rollback was interrupted.
                raise MaintenanceError("rollback") from exc
            reason = str(exc) if isinstance(exc, MaintenanceError) else "unavailable"
            if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc):
                reason = "busy"
            _finish(app, job, reason)
