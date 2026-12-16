"""Whole-snapshot controls for the authenticated admin panel."""
import secrets
import time

from flask import jsonify, request
from flask_login import current_user

from . import config, snapshot_restore, snapshots, ub, web_server
from .database_maintenance import MaintenanceError
from .services.background_scheduler import BackgroundScheduler, use_APScheduler
from .services.worker import WorkerThread

_approvals = {}


def _arm(paths, label, fingerprint):
    instance = BackgroundScheduler._instance
    if instance:
        instance.scheduler.pause()
    try:
        worker = WorkerThread._instance
        if worker and worker.queue.unfinished_tasks:
            raise MaintenanceError("busy")
        ticket = snapshot_restore.queue_restore(*paths, label, fingerprint)
        try:
            web_server.request_restore(ticket)
        except Exception:
            snapshot_restore.cancel_pending(paths[0])
            raise
    except Exception:
        if instance:
            instance.scheduler.resume()
        raise


def _dispatch():
    app = ub.app_DB_path
    paths = app, config.config_calibre_dir, config.config_calibre_uuid
    if config.config_use_google_drive:
        raise MaintenanceError("unsupported")
    if request.method in ("GET", "HEAD"):
        return jsonify(snapshots=snapshots.list_snapshots(app, paths[2]),
                       automatic=bool(use_APScheduler and config.schedule_auto_maintenance),
                       last=snapshot_restore.last_result(app))
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise MaintenanceError("invalid")
    action, label = payload.get("action"), payload.get("id")
    snapshots._date(label)
    if web_server.restore_ticket:
        raise MaintenanceError("busy")
    if action == "pin" and isinstance(payload.get("pinned"), bool):
        snapshots.set_pin(app, paths[2], label, payload["pinned"])
        return jsonify(ok=True)
    if web_server.wsgiserver is None:
        raise MaintenanceError("unsupported")

    # Each admin can have one outstanding, single-use preview.
    owner = current_user.id
    if action == "preview":
        _approvals.pop(owner, None)
        report = snapshot_restore.preview(*paths, label)
        fingerprint = report.pop("fingerprint")
        if report["ready"]:
            token = secrets.token_urlsafe(24)
            _approvals[owner] = (label, token, time.monotonic() + 600, fingerprint)
            report["token"] = token
        return jsonify(report)
    if action == "restore":
        token = payload.get("token")
        approval = _approvals.get(owner)
        if (not approval or approval[0] != label or payload.get("confirm") is not True
                or not isinstance(token, str) or not token.isascii()
                or not secrets.compare_digest(token, approval[1]) or time.monotonic() >= approval[2]):
            raise MaintenanceError("changed")
        del _approvals[owner]
        _arm(paths, label, approval[3])
        return jsonify(ok=True), 202
    raise MaintenanceError("invalid")


def endpoint():
    try:
        with snapshots.lock:
            response = _dispatch()
    except MaintenanceError as exc:
        return jsonify(error=str(exc)), 400 if str(exc) == "invalid" else 409
    except (OSError, RuntimeError, ValueError):
        return jsonify(error="unavailable"), 503
    if request.method in ("GET", "HEAD"):
        response.headers["Cache-Control"] = "private, no-store"
    return response
