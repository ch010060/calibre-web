"""Dashboard telemetry kept separate from the databases being backed up."""
from contextlib import closing
from datetime import date, timedelta
import json
import logging
from pathlib import Path
import sqlite3
from time import monotonic


_DAYS = 30
_latest = None
_log = logging.getLogger(__name__)


def _file(app):
    source = Path(app).resolve()
    target = source.with_name("." + source.name + ".maintenance.db")
    if not source.is_file() or target.is_symlink():
        raise OSError("Unavailable history location")
    return target


def _store(key, report):
    app, library = key
    if not app or not library:
        return
    try:
        day = date.fromisoformat(report["time"][:10])
        with closing(sqlite3.connect(_file(app), timeout=0.2)) as db, db:
            # A rolling slot per calendar day bounds storage without a cleanup job.
            db.execute("CREATE TABLE IF NOT EXISTS runs (library TEXT, slot INTEGER, day TEXT, "
                       "report TEXT, PRIMARY KEY(library, slot))")
            db.execute("INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?)",
                       (library, day.toordinal() % _DAYS, day.isoformat(), json.dumps(report)))
    except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
        _log.warning("Could not record daily maintenance history")


def history(app, library):
    if not app or not library:
        return []
    today = date.today()
    first = (today - timedelta(days=_DAYS - 1)).isoformat()
    last = today.isoformat()
    days = {}
    try:
        path = _file(app)
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone()
                records = db.execute("SELECT day, report FROM runs WHERE library=? "
                                     "AND day BETWEEN ? AND ?", (library, first, last)) if exists else ()
                for day, payload in records:
                    try:
                        record = json.loads(payload)
                        if (isinstance(record, dict) and isinstance(record.get("time"), str)
                                and record["time"][:10] == day and isinstance(record.get("steps"), list)
                                and isinstance(record.get("errors"), list)
                                and all(isinstance(error, str) for error in record["errors"])
                                and all(isinstance(step, dict) and isinstance(step.get("name"), str)
                                        for step in record["steps"])):
                            days[day] = record
                    except (TypeError, ValueError, RecursionError):
                        _log.warning("Skipping unreadable daily maintenance record")
    except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
        _log.warning("Could not read daily maintenance history")
    current = _latest
    if current and current.key == (app, library):
        day = current.report["time"][:10]
        if first <= day <= last:
            days[day] = current.snapshot()
    return [days[day] for day in sorted(days)]


class Run:
    """One local worker executes scheduled tasks sequentially."""

    def __init__(self, app, library, report):
        global _latest
        self.key = app, library
        self.report = report
        self.phases = []
        self.end = None
        self.start = monotonic()
        self.begin("database")
        _latest = self
        # If the worker exits midway, never present an older success for today.
        _store(self.key, dict(time=report["time"], errors=["interrupted"], steps=[], duration=0))

    def begin(self, phase):
        self.phases.append((phase, monotonic() - self.start))

    def snapshot(self):
        end = self.end
        phases = self.phases.copy()
        total = (end if end is not None else monotonic()) - self.start
        stops = [offset for _, offset in phases[1:]] + [total]
        steps = [dict(name=name, start=offset, duration=stop - offset)
                 for (name, offset), stop in zip(phases, stops)]
        return dict(self.report, errors=self.report["errors"].copy(), duration=total,
                    steps=steps, running=end is None)

    def finish(self):
        self.end = monotonic()
        _store(self.key, self.snapshot())
