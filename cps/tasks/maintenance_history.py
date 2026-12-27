"""Dashboard telemetry kept separate from the databases being backed up."""
from contextlib import closing
from datetime import date, timedelta
import json
import logging
from pathlib import Path
import sqlite3
from time import monotonic

from scripts import maintenance_events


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


def _result(name, report, metrics):
    fields = {
        "database": ("rows", "unknown"), "search": ("library", "uploaded", "index", "repaired",
                                                    "aliases_updated", "vector_missing"),
        "cache": ("files",), "retention": ("retired",), "inventory": ("inventory",),
    }
    values = metrics.get(name, report.get(name))
    if name == "catalog":
        values = report.get("catalog_changes")
    if not isinstance(values, dict):
        values = {k: report[k] for k in fields.get(name, ()) if k in report}
    error = next((e for e in report["errors"] if e.startswith(name + "/")), None)
    if name == "inventory" and any(e.startswith("intake/") for e in report["errors"]):
        return "failed", values
    if error:
        return ("interrupted" if error.endswith("/stopped") else "failed"), values
    if values.get("skipped") is True:
        return "skipped", values
    if name in ("database", "coverage", "catalog", "reconnect"):
        return "ok", values
    if name == "processing":
        # Existing per-book totals aren't failures incurred by this attempt.
        values = {"updated": values.get("updated", 0)}
    if any(values.get(k) for k in ("index", "files", "inventory")):
        return "ok", values
    return maintenance_events.outcome(values), values


class Run:
    """One local worker executes scheduled tasks sequentially."""

    def __init__(self, app, library, report, journal=None):
        global _latest
        self.key = app, library
        self.report = report
        self.journal = journal
        self.metrics = {}
        self.phases = []
        self.end = None
        self.start = monotonic()
        self.begin("database")
        _latest = self
        # If the worker exits midway, never present an older success for today.
        _store(self.key, dict(time=report["time"], errors=["interrupted"], steps=[], duration=0))

    def begin(self, phase):
        if self.journal:
            state, counts = self._last()
            self.journal.begin(phase, counts, state)
        self.phases.append((phase, monotonic() - self.start))

    def _last(self):
        if not self.phases:
            return "ok", {}
        name = self.phases[-1][0]
        state, counts = _result(name, self.report, self.metrics)
        self.report.setdefault("phase_states", {})[name] = state
        return state, counts

    def _publish(self):
        last, values = self._last()
        report = self.report
        states = set(report["phase_states"].values())
        if report.get("backup_status") == "skipped" and "database/disabled" in report["errors"]:
            state = "skipped"
        elif "interrupted" in states:
            state = "interrupted"
        elif report["errors"]:
            state = "partial" if "rows" in report else "failed"
        elif "partial" in states or report.get("creator_requests", {}).get("error"):
            state = "partial"
        elif report.get("creator_paused") or "deferred" in states:
            state = "deferred"
        elif (report.get("backup_status") == "verified_unchanged" and not report.get("rows")
              and not any(v == "ok" for k, v in report["phase_states"].items()
                          if k not in ("database", "inventory", "coverage", "catalog", "reconnect"))):
            state = "unchanged"
        else:
            state = "ok"
        report.update(attempt=self.journal.row["id"], state=state)
        keys = ("rows", "files", "library", "uploaded", "index", "repaired", "covers", "pages",
                "creator_banners", "creator_backdrops")
        counts = {k: report[k] for k in keys if k in report}
        counts.update({k: report["intake"][k] for k in ("new", "checked", "issues") if k in report.get("intake", {})})
        counts["repeated_assets"] = sum(self.metrics.get(k, {}).get("repeated", 0)
                                        for k in ("creator_banners", "creator_backdrops"))
        if counts["repeated_assets"]:
            report["repeated_assets"] = counts["repeated_assets"]
        # Keep raw error strings, account names and paths out of shared telemetry.
        reason = report.get("creator_paused", "")
        if report["errors"]:
            reason = report["errors"][0].split("/")[0]
        elif not reason:
            reason = next((k for k, v in report["phase_states"].items() if v in ("partial", "deferred")), "")
        self.journal.finish(state, counts, reason, last_state=last, last_counts=values)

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
        if self.journal:
            self._publish()
        _store(self.key, self.snapshot())
