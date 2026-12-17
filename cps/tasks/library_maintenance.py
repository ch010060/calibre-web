"""Admin previews are single use, tied to an operator and never sent to the browser."""
from datetime import datetime, timezone
import secrets
from threading import RLock
import time

from flask import abort, jsonify, request
from flask_login import current_user

from .. import config, constants, logger, ub
from ..cache_maintenance import maintain_cache
from ..database_maintenance import MaintenanceError
from ..services.worker import CalibreTask, WorkerThread, STAT_FINISH_SUCCESS
from ..task_progress import partial
from . import thumbnail_coverage
from .thumbnail import TaskGenerateContentThumbnails, TaskGenerateCoverThumbnails, TaskMigrateContentThumbnailCache


class Panel:
    def __init__(self, factory, protected):
        self.factory = factory
        self.protected = protected
        self.lock = RLock()
        self.active = self.last = self.approval = None

    def discard(self, task):
        with self.lock:
            task.approved = None
            if self.active is task:
                self.active = self.last = self.approval = None

    def finish(self, task, result, plan):
        with self.lock:
            self.last = dict(result, action=task.action, time=datetime.now(timezone.utc).isoformat())
            if self.active is task:
                self.active = None
            self.approval = None
            if task.owner is not None and task.action == "scan" and plan and not result.get("error"):
                self.approval = dict(owner=task.owner, token=secrets.token_urlsafe(24),
                                     plan=plan, until=time.monotonic() + 600)

    def enqueue(self, action, owner=None, payload=None):
        with self.lock:
            if self.active:
                return False
            plan = None
            if action in self.protected:
                pending = self.approval
                if (not pending or pending["owner"] != owner or pending["until"] <= time.monotonic()
                        or not payload or payload.get("confirm") is not True
                        or payload.get("token") != pending["token"]):
                    abort(409)
                plan = pending["plan"]
            task = self.factory(action, owner, plan)
            task.on_scope_change = self.discard
            self.approval = None
            self.active = task
            try:
                WorkerThread.add(current_user.name if owner is not None else None, task)
            except Exception:
                self.active = None
                raise
            return True

    def endpoint(self, actions, **extra):
        if request.method == "POST":
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or payload.get("action") not in actions:
                abort(400)
            if not self.enqueue(payload["action"], current_user.id, payload):
                abort(409)
        with self.lock:
            state = dict(running=self.active.action if self.active else None, last=self.last, **extra)
            state["task_id"] = str(self.active.id) if self.active else None
            pending = self.approval
            if pending and pending["owner"] == current_user.id and pending["until"] > time.monotonic():
                state.update(token=pending["token"], expires=pending["until"] - time.monotonic())
            response = jsonify(state)
            response.headers["Cache-Control"] = "private, no-store"
            return response, 202 if request.method == "POST" else 200


class CacheMaintenance(CalibreTask):
    generators = {"covers": TaskGenerateCoverThumbnails, "pages": TaskGenerateContentThumbnails,
                  "migrate": TaskMigrateContentThumbnailCache}

    def __init__(self, action="scan", owner=None, approved=None):
        super().__init__("")
        self.action, self.owner, self.approved = action, owner, approved

    @property
    def name(self):
        return "Thumbnail maintenance · " + self.action

    @property
    def is_cancellable(self):
        return False

    def run(self, worker_thread):
        result, plan = {}, None
        try:
            if self.action in self.generators:
                worker = self.generators[self.action]()
                worker.start(worker_thread)
                result = dict(generated=getattr(worker, "generated", getattr(worker, "migrated", 0)),
                              skipped=worker.skipped, failed=worker.failed)
                if worker.stat != STAT_FINISH_SUCCESS or worker.failed:
                    if result["generated"] or worker.skipped:
                        partial()
                    raise MaintenanceError("partial")
            else:
                if config.config_use_google_drive or (self.action == "cleanup" and not self.approved):
                    raise MaintenanceError("library")
                paths = ub.app_DB_path, config.config_calibre_dir, config.config_calibre_uuid, constants.CACHE_DIR
                if self.action == "scan":
                    _, result, plan = thumbnail_coverage.scan(*paths)
                else:
                    result, plan = maintain_cache(*paths, self.approved, scheduled=self.action == "inventory")
            self.message = ", ".join("{}={}".format(k, v) for k, v in result.items())
            self._handleSuccess()
        except MaintenanceError as exc:
            result["error"] = str(exc)
            self._handleError("Cache maintenance stopped (" + str(exc) + ")")
        except Exception as exc:
            logger.create().error("Thumbnail maintenance failed (%s)", type(exc).__name__)
            result["error"] = "unavailable"
            self._handleError("Thumbnail maintenance failed")
        finally:
            self.approved = None
            cache_panel.finish(self, result, plan)


cache_panel = Panel(CacheMaintenance, ("cleanup",))


def cache_endpoint():
    actions = []
    if not config.config_use_google_drive:
        actions.extend(("scan", "cleanup"))
    if config.schedule_generate_book_covers:
        actions.append("covers")
    if config.config_content_thumbs_enabled:
        actions.extend(("pages", "migrate"))
    coverage = None if config.config_use_google_drive else thumbnail_coverage.latest(
        ub.app_DB_path, config.config_calibre_dir, config.config_calibre_uuid, constants.CACHE_DIR)
    return cache_panel.endpoint(actions, coverage=coverage)
