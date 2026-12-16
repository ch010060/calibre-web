"""One maintenance job at a time on the existing single-process worker."""
from datetime import datetime, timezone
from pathlib import Path
import secrets
from threading import RLock
import time

from flask import abort, jsonify, request
from flask_babel import lazy_gettext as N_
from flask_login import current_user

from .. import config, logger, snapshots, ub
from ..database_maintenance import MaintenanceError, maintain
from ..services.worker import CalibreTask, WorkerThread

_lock = RLock()
_running = None
_last = None
_scan = None
_approval = None
_TTL = 600
_NAMES = {"backup": N_("Back up databases"), "scan": N_("Scan for missing books"),
          "cleanup": N_("Clean up missing book references")}


def _settings():
    return ub.app_DB_path, config.config_calibre_dir, config.config_calibre_uuid


def _discard(task):
    global _running, _last, _scan, _approval
    with _lock:
        task.approval = None
        if _running is task:
            _running = _last = _scan = _approval = None


class TaskDatabaseMaintenance(CalibreTask):
    def __init__(self, action="scan", owner=None, approval=None):
        super().__init__("")
        self.action = action
        self.owner = owner
        self.approval = approval
        self.on_scope_change = _discard

    @property
    def name(self):
        return _NAMES[self.action]

    @property
    def is_cancellable(self):
        return False

    def run(self, worker_thread):
        global _running, _last, _scan, _approval
        with _lock:
            if _running is not None and _running is not self:
                self._handleError("Database maintenance already queued")
                return
            _running = self
        result = {"action": self.action}
        plan = None
        try:
            if config.config_use_google_drive:
                raise MaintenanceError("library")
            approved = None
            if self.action == "cleanup":
                if not self.approval or time.monotonic() >= self.approval["until"]:
                    raise MaintenanceError("changed")
                approved = self.approval["plan"]
            data, plan = maintain(*_settings(), self.action, approved)
            result.update(data)
            self._handleSuccess()
        except MaintenanceError as exc:
            result["error"] = str(exc)
            self._handleError("Database maintenance stopped (" + str(exc) + ")")
        except Exception as exc:
            logger.create().error("Database maintenance failed (%s)", type(exc).__name__)
            result["error"] = "unavailable"
            self._handleError("Database maintenance failed")
        finally:
            result["time"] = datetime.now(timezone.utc).isoformat()
            with _lock:
                _running = None
                _last = result
                if self.action != "backup":
                    _scan = result
                    _approval = None
                    if self.owner is not None and plan and result.get("missing") and self.action == "scan":
                        _approval = dict(user=self.owner, token=secrets.token_urlsafe(24), plan=plan,
                                         until=time.monotonic() + _TTL)
                self.approval = None


def status():
    with _lock:
        now = time.monotonic()
        values = dict(running=_running.action if _running else None, last=_last, scan=_scan)
        values["task_id"] = str(_running.id) if _running else None
        if (_approval and not _running and _approval["user"] == current_user.id
                and now < _approval["until"]):
            values["token"] = _approval["token"]
            values["expires"] = _approval["until"] - now
    root = Path(ub.app_DB_path).resolve().parent / ".calibre-web-backups"
    if root.is_dir() and not root.is_symlink():
        folders = [p.name for p in root.iterdir() if not p.is_symlink() and p.is_dir()
                   and not p.name.endswith(".incomplete") and (p / "metadata.db").is_file()
                   and (p / "app.db").is_file()]
        latest = snapshots.latest_folder(ub.app_DB_path)
        values["latest"] = latest.name if latest else None
        values["backups"] = len(folders)
    response = jsonify(values)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def submit():
    global _running, _approval
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("action") not in ("backup", "scan", "cleanup"):
        abort(400)
    action = payload["action"]
    with _lock:
        if _running:
            abort(409)
        approval = None
        if action == "cleanup":
            if (not _approval or _approval["user"] != current_user.id
                    or not isinstance(payload.get("token"), str) or payload["token"] != _approval["token"]
                    or time.monotonic() >= _approval["until"] or payload.get("confirm") is not True):
                abort(409)
            approval = _approval
        if action != "backup":
            _approval = None
        _running = TaskDatabaseMaintenance(action, current_user.id, approval)
        try:
            WorkerThread.add(current_user.name, _running)
        except Exception:
            _running = None
            raise
    return status(), 202
