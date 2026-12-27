"""Admin-only, single-stage retries. Never resubmit an entire scheduled job."""
from contextlib import closing
from pathlib import Path
import sqlite3
from threading import RLock
from time import monotonic

from flask import abort, jsonify, request
from flask_login import current_user

from scripts import intake_status, maintenance_events as events
from .. import config, database_maintenance, ub
from ..services.worker import CalibreTask, WorkerThread


_lock = RLock()
_active = None


def _scope():
    return ub.app_DB_path, config.config_calibre_uuid


def _enabled():
    return (getattr(config, "schedule_auto_maintenance", False) and not config.config_use_google_drive
            and not getattr(config, "schedule_daily_paused", False))


def _jobs(scope):
    return {key: events.recent(*scope, key, strict=True) for key in ("daily", "tags", "retry")}


def controls(scope, jobs):
    enabled = bool(all(scope) and _enabled())
    try:
        state = events.control(*scope)
    except (sqlite3.Error, OSError, RuntimeError, ValueError, OverflowError, TypeError):
        enabled = False
        state = dict(version="", paused_until=None)
    with _lock:
        active = _active.action if _active and _active.bound == scope else None
    busy = next((row for runs in jobs.values() for row in runs if row.get("state") == "running"), None)
    if busy and not active:
        active = busy.get("phase") or busy.get("job", "daily")
    pressure = intake_status.foreground()
    return dict(state, enabled=enabled, active=active, pressure=pressure,
                blocked=bool(active or pressure or not enabled or state["paused_until"]),
                retryable=events.retryable(jobs) if enabled else [],
                hour=getattr(config, "schedule_start_time", 4), duration=getattr(config, "schedule_duration", 30))


def _release(task):
    global _active
    with _lock:
        if _active is task:
            _active = None


def _execute(phase, settings, worker, guard):
    from .maintenance_retry import execute
    return execute(phase, settings, worker, guard)


class _Deferred(Exception):
    pass


class Retry(CalibreTask):
    name = "Retry maintenance stage"
    is_cancellable = False

    def __init__(self, scope, phase, attempt):
        super().__init__(phase)
        self.bound, self.action, self.attempt = scope, phase, attempt
        self.directory = config.config_calibre_dir
        self.on_scope_change = _release

    def run(self, worker_thread):
        try:
            with intake_status.worker_lock(self.bound[0]):
                try:
                    jobs = _jobs(self.bound)
                except RuntimeError:
                    self._handleError("Retry history unavailable")
                    return
                if (self.bound != _scope() or self.directory != config.config_calibre_dir or not _enabled()
                        or dict(phase=self.action, attempt=self.attempt) not in events.retryable(jobs)):
                    self._handleError("Stale maintenance request")
                    return
                self._retry(worker_thread, jobs["daily"][0]["id"])
        except BlockingIOError:
            self._handleError("Maintenance is already running")
        finally:
            _release(self)

    def _retry(self, worker_thread, parent):
        journal = events.Journal(*self.bound, "retry", phase=self.action, parent=parent)
        journal.begin(self.action)
        if not journal.library:
            self._handleError("Retry history unavailable")
            return
        state, counts, reason = "interrupted", {}, ""
        try:
            path = Path(self.directory).resolve(strict=True) / "metadata.db"
            stamp = database_maintenance._catalog_stamp(path)
            with closing(database_maintenance._connect(Path(self.bound[0]).resolve())) as db:
                db.execute("ATTACH DATABASE ? AS catalog", (path.as_uri() + "?mode=ro",))
                if not database_maintenance._identity(db, path, self.bound[1]):
                    raise database_maintenance.MaintenanceError("empty")
            next_check = 0

            def guard():
                nonlocal next_check
                if (self.bound != _scope() or self.directory != config.config_calibre_dir or not _enabled()
                        or stamp != database_maintenance._catalog_stamp(path)):
                    raise _Deferred("changed")
                busy = intake_status.foreground()
                if busy:
                    raise _Deferred(busy)
                if monotonic() >= next_check:
                    busy = events.pause_reason(*self.bound)
                    if not busy:
                        with closing(sqlite3.connect(Path(self.bound[0]).resolve().as_uri() + "?mode=ro",
                                                     uri=True, timeout=0.15)) as db:
                            busy = intake_status.pressure(db)
                    if busy:
                        raise _Deferred(busy)
                    next_check = monotonic() + 1

            guard()
            state, counts = _execute(self.action, config, worker_thread, guard)
        except _Deferred as exc:
            state, reason = "deferred", str(exc)
        except Exception as exc:
            state, reason = "failed", type(exc).__name__
        finally:
            journal.finish(state, counts, reason)
        if state in ("ok", "unchanged", "cooldown"):
            self._handleSuccess()
        else:
            self._handleError("Maintenance retry " + state)


def endpoint():
    global _active
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400)
    action = body.get("action")
    scope = _scope()
    if action in ("pause", "resume"):
        minutes = body.get("minutes") if action == "pause" else 0
        if (type(minutes) is not int or (action == "pause" and minutes not in (15, 60, 180))
                or not isinstance(body.get("version"), str)):
            abort(400)
        if not _enabled() or not all(scope):
            abort(409)
        try:
            if not events.change_pause(*scope, body["version"], minutes):
                abort(409)
            return jsonify(events.control(*scope))
        except (sqlite3.Error, OSError, RuntimeError, ValueError):
            abort(503)
    phase, attempt = body.get("phase"), body.get("attempt")
    if action != "retry" or phase not in events.PHASES or not isinstance(attempt, str):
        abort(400)
    with _lock:
        try:
            info = controls(scope, _jobs(scope))
        except RuntimeError:
            abort(503)
        if (_active or info["blocked"] or dict(phase=phase, attempt=attempt) not in info["retryable"]
                or scope != _scope()):
            abort(409)
        task = _active = Retry(scope, phase, attempt)
        try:
            WorkerThread.add(current_user.name, task)
        except Exception:
            _release(task)
            raise
    return jsonify(task_id=str(task.id), phase=phase), 202
