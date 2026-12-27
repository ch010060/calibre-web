"""Bounded per-attempt telemetry for both Python runtimes. No dependency on Flask."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
from statistics import median
from time import monotonic
from uuid import uuid4


_log = logging.getLogger(__name__)
_CODE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,63}")
_LIMIT = 500


def _now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _path(app):
    if app:
        app = Path(app).resolve()
        path = app.with_name("." + app.name + ".maintenance.db")
        if app.is_file():
            if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
                raise OSError("Invalid maintenance file")
            return path
    return None


def _counts(values):
    return {k: v for k, v in values.items() if type(v) is int and v >= 0 and _CODE.fullmatch(k)}


def outcome(values):
    """Distinguish soft failures from a successful, empty queue."""
    children = [outcome(v) for v in values.values() if isinstance(v, dict)]
    if values.get("error") or values.get("failed") or values.get("issues") or "partial" in children:
        return "partial"
    if any(values.get(k) for k in ("busy", "paused", "deferred")) or "deferred" in children:
        return "deferred"
    if values.get("cooldown") and not values.get("checked"):
        return "cooldown"
    if any(values.get(k) for k in ("written", "checked", "generated", "removed", "updated", "uploaded",
                                  "repaired", "aliases_updated", "staged", "retired", "books", "new")):
        return "ok"
    return "ok" if "ok" in children else "unchanged"


def schedule_status(rows, hour, minute, now=None, grace=15):
    now = now or datetime.now()
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not rows:
        return "unverified"
    if rows[0]["started"][:16] >= due.isoformat(timespec="minutes"):
        return rows[0]["state"]
    return "pending" if now < due + timedelta(minutes=grace) else "overdue"


def alerts(row, previous):
    """Use prior successful attempts, never treating absent metrics as zero."""
    counts = row["counts"]
    notes = [key for key in ("repeated", "repeated_assets") if counts.get(key)]
    prior = [r for r in previous if r["state"] in ("ok", "unchanged", "cooldown")][:7]
    for key in ("covers", "pages", "uploaded", "repaired", "creator_banners", "creator_backdrops"):
        values = [r["counts"][key] for r in prior if key in r.get("counts", {})]
        if counts.get(key, 0) >= max(100, counts.get("library", 0) * 0.2, 3 * median(values) if values else 0):
            notes.append("spike_" + key)
    if counts.get("repaired") and len(prior) >= 2 and all(r.get("counts", {}).get("repaired") for r in prior[:2]):
        notes.append("recurrent_vector_repair")
    for step in row["steps"]:
        times = [s["duration"] for run in prior for s in run["steps"]
                 if s["name"] == step["name"] and isinstance(s.get("duration"), (int, float))]
        if len(times) >= 3 and isinstance(step.get("duration"), (int, float)):
            typical = median(times)
            if step["duration"] > 3 * typical and step["duration"] - typical >= 15:
                notes.append("slow_" + step["name"])
    return notes


class Journal:
    """No transaction spans the monitored work. Persist at phase boundaries only."""

    def __init__(self, app, library, job):
        self.app, self.library = app, library
        self.start = monotonic()
        self.row = dict(id=uuid4().hex, job=job, started=_now(), pid=os.getpid(),
                        source="web" if job == "daily" else "local_tags_daily",
                        state="running", steps=[], counts={}, reason="")
        self._save()

    def _save(self):
        if not self.library:
            return
        try:
            path = _path(self.app)
            if not path:
                return
            row = self.row
            row.update(updated=_now(), duration=monotonic() - self.start)
            with closing(sqlite3.connect(path, timeout=0.15)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS attempts (library TEXT, job TEXT, id TEXT PRIMARY KEY, "
                           "started TEXT, payload TEXT)")
                db.execute("INSERT INTO attempts VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                           (self.library, row["job"], row["id"], row["started"], json.dumps(row)))
                if row["state"] != "running":
                    db.execute("DELETE FROM attempts WHERE rowid IN (SELECT rowid FROM attempts "
                               "WHERE library=? AND job=? ORDER BY rowid DESC LIMIT -1 OFFSET ?)",
                               (self.library, row["job"], _LIMIT))
        except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError):
            _log.warning("Could not record maintenance attempt")
            self.library = None

    def _close_step(self, state, counts):
        elapsed = monotonic() - self.start
        if self.row["steps"]:
            step = self.row["steps"][-1]
            step.update(duration=elapsed - step["start"], state=state, counts=_counts(counts or {}))
            if counts and step["name"] == "creator_discovery":
                step["parts"] = {key: dict(duration=seconds, state=outcome(counts[key]),
                                           counts=_counts(counts[key]))
                                 for key, seconds in counts.get("durations", {}).items()
                                 if isinstance(counts.get(key), dict)}
        return elapsed

    def begin(self, name, counts=None, state="ok"):
        start = self._close_step(state, counts)
        self.row["steps"].append(dict(name=name, start=start, state="running", counts={}))
        self._save()

    def finish(self, state, counts, reason="", *, last_state=None, last_counts=None):
        self._close_step(last_state or state, counts if last_counts is None else last_counts)
        self.row.update(state=state, counts=_counts(counts), ended=_now(),
                        reason=reason if reason and _CODE.fullmatch(reason) else "")
        self._save()


def _alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    if os.name != "posix":
        return pid == os.getpid()
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def recent(app, library, job):
    """Newest first. Old installations need no migration until a worker actually runs."""
    rows = []
    try:
        path = _path(app)
        if not library or not path or not path.is_file():
            return []
        first = (datetime.now().astimezone().date() - timedelta(days=29)).isoformat()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='attempts'").fetchone():
                return []
            for payload, in db.execute("SELECT payload FROM attempts WHERE library=? AND job=? AND started>=? "
                                       "ORDER BY rowid DESC LIMIT ?", (library, job, first, _LIMIT)):
                try:
                    row = json.loads(payload)
                    pid = row.pop("pid")
                    if not isinstance(row["counts"], dict) or not isinstance(row["steps"], list):
                        continue
                    row["counts"] = _counts(row["counts"])
                    if not all(isinstance(s, dict) and isinstance(s.get("name"), str) for s in row["steps"]):
                        continue
                    datetime.fromisoformat(row["started"])
                    if row["state"] == "running" and not _alive(pid):
                        row["state"] = "interrupted"
                        if row["steps"]:
                            row["steps"][-1]["state"] = "interrupted"
                    rows.append(row)
                except (TypeError, ValueError, KeyError, OverflowError, AttributeError, RecursionError):
                    _log.warning("Skipping unreadable maintenance attempt")
        for i, row in enumerate(rows):
            row["alerts"] = alerts(row, rows[i+1:]) if row["state"] != "running" else []
    except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError, KeyError, AttributeError):
        _log.warning("Could not read maintenance attempts")
        return []
    return rows
