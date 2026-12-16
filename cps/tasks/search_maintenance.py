"""Serialize web, daily and admin index jobs on the existing library worker."""
from flask import abort

from .. import config, logger, search_warmup
from ..services.worker import STAT_WAITING
from ..task_progress import skipped
from .library_maintenance import Panel
from .meilisearch_index import TaskReindexMeilisearch


def enabled():
    return (config.config_meilisearch_enabled and config.config_meilisearch_host
            and not config.config_use_google_drive)


class SearchMaintenance(TaskReindexMeilisearch):
    def __init__(self, action="sync", owner=None, approved=None):
        if action == "auto":
            # Internal only. Never attach a manual bulk approval to a catalog event.
            action, owner, approved = "sync", None, None
        super().__init__(action, approved, self.finished)
        self.owner = owner
        self.pending = False

    def run(self, worker_thread):
        with search_panel.lock:
            if search_panel.active not in (None, self):
                # A scheduled job coinciding with a manual preview must not consume it.
                search_panel.active.pending = True
                skipped()
                self._handleSuccess()
                return
            search_panel.active = self
        super().run(worker_thread)
        # The standalone cron path runs without DailyMaintenance. Manual scans
        # and catalog edits use the same worker but should not renew keep-alive.
        if self.scheduled and self.action == "sync":
            search_warmup.warm_async()

    def finished(self, result, plan):
        with search_panel.lock:
            search_panel.finish(self, result, plan)
            if self.pending:
                request_sync()


_PROTECTED = ("sync", "rebuild", "repair")
search_panel = Panel(SearchMaintenance, _PROTECTED)


def request_sync():
    """A catalog commit is already durable. Never fail that request if queuing fails."""
    try:
        if not enabled():
            return False
        with search_panel.lock:
            active = search_panel.active
            if active:
                # A waiting sync will see this change. Changes during a run need one more pass.
                if active.stat != STAT_WAITING or active.action != "sync":
                    active.pending = True
            else:
                search_panel.enqueue("auto")
        return True
    except Exception as exc:
        logger.create().warning("Index sync not queued (%s). Retry at next sync.", type(exc).__name__)
        return False


def search_endpoint():
    if not enabled():
        abort(400)
    return search_panel.endpoint(("scan",) + _PROTECTED)
