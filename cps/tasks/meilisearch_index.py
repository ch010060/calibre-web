"""Maintenance worker for scheduled and explicitly approved index changes."""
from .. import logger
from ..database_maintenance import MaintenanceError
from ..meili_sync import reconcile
from ..services.worker import CalibreTask


class TaskReindexMeilisearch(CalibreTask):
    def __init__(self, action="sync", approved=None, on_finish=None):
        super().__init__("")
        self.action = action
        self.approved = approved
        self.on_finish = on_finish

    @property
    def name(self):
        return {"scan": "Scan Meilisearch", "rebuild": "Reindex Meilisearch"}.get(self.action, "Sync Meilisearch")

    @property
    def is_cancellable(self):
        return False

    def run(self, worker_thread):
        plan = None
        try:
            result, plan = reconcile(self.action, self.approved)
            self.message = ("Documents: {indexed}, uploaded: {uploaded}, removed: {removed}, "
                            "pending: {stale}, unknown: {unknown}").format(**result)
            self._handleSuccess()
        except MaintenanceError as exc:
            result = {"error": str(exc)}
            self._handleError("Meilisearch stopped (" + str(exc) + ")")
        except Exception as exc:
            logger.create().error("Meilisearch maintenance stopped (%s)", type(exc).__name__)
            result = {"error": "unavailable"}
            self._handleError("Meilisearch maintenance failed")
        finally:
            self.approved = None
            if self.on_finish:
                self.on_finish(result, plan)
