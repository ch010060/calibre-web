"""Task snapshots and bounded, library-specific execution history."""
from contextlib import closing
import json
import logging
import sqlite3
import time

from .tasks import maintenance_history

_log = logging.getLogger(__name__)
_LIMIT = 500
ACTIVE = ("queued", "running", "stopping")


def scope():
    from . import config, ub
    return ub.app_DB_path, getattr(config, "config_calibre_uuid", None)


def bind(task, username):
    """Bind to the account and library at enqueue time, not at display time."""
    from flask import has_request_context
    from flask_login import current_user
    task.scope = scope()
    if not task.system and has_request_context():
        try:
            if getattr(current_user, "name", None) == username:
                task.account = current_user.id
        except (AttributeError, RuntimeError):
            # An unavailable login context must not prevent the job itself.
            _log.warning("Could not bind task owner")


def visible(item, user):
    task = item.task
    if item.hidden or (task.scope and task.scope != scope()):
        return False
    return user.role_admin() or (not task.system and item.user == user.name
                                 and task.account is not None and task.account == user.id)


def _iso(value):
    return value.astimezone().isoformat(timespec="milliseconds") if value else None


def percent(task, data):
    if task.state == "done":
        return 100
    if data["label"]:
        if not data["total"] or data["done"] is None:
            return None
        return min(100, max(0, round(data["done"] * 100 / data["total"], 2)))
    if 0 < task.progress < 1:
        return round(task.progress * 100, 2)
    return None


def snapshot(item, *, persist=False):
    task = item.task
    with task.lifecycle:
        kind, state = type(task).__name__, task.state
        data = task.tracker.snapshot(state == "running")
        if task.activity:
            source = "activity"
        elif task.scheduled:
            source = "scheduled"
        else:
            source = "auto" if task.system else "manual"
        waited = (task.start_tick or task.end_tick or time.monotonic()) - (task.queued_tick or time.monotonic())
        # Never copy free-form message text, paths or exception details into persistent history.
        return dict(id=str(task.id), kind=kind, action=getattr(task, "action", ""), source=source,
                    planned=getattr(task, "planned", []),
                    user=str(item.user), state=state, progress=percent(task, data),
                    name=kind if persist else str(task.name),
                    message="" if persist or not task.message else str(task.message),
                    error=str(task.error) if not persist and task.error else None,
                    added_at=_iso(task.start_time if task.activity else item.added),
                    started_at=_iso(task.start_time), ended_at=_iso(task.end_time),
                    updated_at=_iso(task.end_time or task.tracker.updated or task.start_time or item.added),
                    queue_ms=0 if task.activity else max(0, round(waited * 1000)),
                    elapsed_ms=round(task.runtime.total_seconds() * 1000) if task.start_time else None,
                    cancellable=state in ("queued", "running") and bool(task.is_cancellable), **data)


def record(item, starting=False):
    """Best effort. A crash between the two writes leaves an interrupted run."""
    try:
        task = item.task
        if item.hidden or task.activity or not task.scope or not all(task.scope):
            return
        app, library = task.scope
        row = snapshot(item, persist=True)
        if starting:
            row.update(state="interrupted", elapsed_ms=None, progress=None, cancellable=False)
        payload = json.dumps(row, allow_nan=False)
        with closing(sqlite3.connect(maintenance_history._file(app), timeout=0.15)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS task_runs (library TEXT, slot INTEGER, seq INTEGER, "
                       "task TEXT, account INTEGER, payload TEXT, PRIMARY KEY(library,slot))")
            # One worker writes in order. Reuse the starting slot for its final snapshot.
            found = db.execute("SELECT seq FROM task_runs WHERE library=? AND task=?",
                               (library, row["id"])).fetchone()
            seq = found[0] if found else db.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM task_runs WHERE library=?", (library,)).fetchone()[0]
            db.execute("INSERT OR REPLACE INTO task_runs VALUES(?,?,?,?,?,?)",
                       (library, seq % _LIMIT, seq, row["id"], task.account, payload))
    except Exception as exc:
        _log.warning("Cannot record task duration (%s)", type(exc).__name__)


def history(user):
    app, library = scope()
    if not app or not library:
        return []
    rows = []
    try:
        path = maintenance_history._file(app)
        if not path.is_file():
            return []
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_runs'").fetchone():
                return []
            for payload, in db.execute("SELECT payload FROM task_runs WHERE library=? AND (? OR account=?) "
                                       "ORDER BY seq DESC LIMIT ?", (library, user.role_admin(), user.id, _LIMIT)):
                try:
                    row = json.loads(payload)
                    if (isinstance(row, dict) and isinstance(row.get("id"), str)
                            and (user.role_admin() or row.get("user") == user.name)):
                        rows.append(row)
                except (ValueError, TypeError, RecursionError):
                    _log.warning("Invalid task history record")
    except (OSError, sqlite3.Error):
        _log.warning("Task history unavailable")
    return rows
