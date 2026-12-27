"""Latest verified thumbnail counts. No cleanup permissions or book data are persisted."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
from pathlib import Path
import sqlite3

from ..cache_maintenance import maintain_cache
from ..database_maintenance import MaintenanceError, _catalog_stamp
from . import maintenance_history


FIELDS = ("covers", "missing_covers", "pages", "missing_pages", "bad_sources", "bad_archives")
_MAX_AGE = timedelta(hours=36)
_log = logging.getLogger(__name__)
# The maintenance worker serializes manual and scheduled jobs.
_active = None
_unsaved = None


def _stamp(directory, cache):
    catalog = (Path(directory) / "metadata.db").resolve(strict=True)
    signature = (catalog, _catalog_stamp(catalog), Path(cache).resolve())
    return sha256(repr(signature).encode()).hexdigest()


def _counts(data):
    values = {field: data[field] for field in FIELDS}
    if (any(type(value) is not int or value < 0 for value in values.values())
            or values["missing_covers"] > values["covers"] or values["missing_pages"] > values["pages"]):
        raise ValueError("Invalid coverage")
    return values


def _record(app, library, summary=None, stamp=None):
    """Like the daily report, telemetry must not disable a manual scan or stop unrelated work."""
    global _unsaved
    try:
        _store(app, library, summary, stamp)
        _unsaved = None
    except (OSError, sqlite3.Error, RuntimeError):
        _log.warning("Could not save thumbnail coverage")
        _unsaved = (app, library)


def _store(app, library, summary, stamp):
    with closing(sqlite3.connect(maintenance_history._file(app), timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS thumbnail_coverage (library TEXT PRIMARY KEY, "
                   "summary TEXT, stamp TEXT, pending INTEGER NOT NULL)")
        if summary is None:
            # A worker exit must not replace the last verified counts with partial totals.
            db.execute("INSERT INTO thumbnail_coverage(library, pending) VALUES (?, 1) "
                       "ON CONFLICT(library) DO UPDATE SET pending=1", (library,))
        else:
            db.execute("INSERT OR REPLACE INTO thumbnail_coverage VALUES (?, ?, ?, 0)",
                       (library, json.dumps(summary), stamp))


def scan(app, directory, library, cache, *, scheduled=False, guard=None, intake=None, retry_guard=None):
    global _active
    if not all((app, directory, library, cache)):
        raise MaintenanceError("library")
    _active = (app, library)
    try:
        _record(app, library)
        stamp = _stamp(directory, cache)
        if guard:
            guard()
        options = {"intake": intake} if intake else {}
        if retry_guard:
            options["retry_guard"] = retry_guard
        result, plan = maintain_cache(app, directory, library, cache, coverage_only=scheduled, **options)
        if guard:
            guard()
        if stamp != _stamp(directory, cache):
            raise MaintenanceError("changed")
        summary = dict(_counts(result), time=datetime.now(timezone.utc).isoformat(),
                       source="scheduled" if scheduled else "manual")
        _record(app, library, summary, stamp)
        return summary, result, plan
    finally:
        _active = None


def latest(app, directory, library, cache):
    """Dashboard reads one row and file metadata, never the thumbnail tree."""
    if not app or not library:
        return None
    if _unsaved == (app, library):
        return {"interrupted": True}
    try:
        path = maintenance_history._file(app)
        if not path.is_file():
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                              "AND name='thumbnail_coverage'").fetchone():
                return None
            row = db.execute("SELECT summary, stamp, pending FROM thumbnail_coverage WHERE library=?",
                             (library,)).fetchone()
        if not row:
            return None
        payload, stamp, pending = row
        interrupted = bool(pending and _active != (app, library))
        if not payload:
            return {"interrupted": True} if interrupted else None
        data = json.loads(payload)
        if data["source"] not in ("manual", "scheduled"):
            raise ValueError("Invalid source")
        age = datetime.now(timezone.utc) - datetime.fromisoformat(data["time"])
        try:
            stale = stamp != _stamp(directory, cache) or not timedelta() <= age <= _MAX_AGE
        except (OSError, RuntimeError, TypeError):
            stale = True
        return dict(_counts(data), source=data["source"], time=data["time"],
                    interrupted=interrupted, stale=stale or interrupted)
    except (KeyError, OSError, sqlite3.Error, ValueError, TypeError, RuntimeError, OverflowError):
        _log.warning("Could not read thumbnail coverage")
        return {"interrupted": True}
