"""Maintenance worker for scheduled and explicitly approved index changes."""
from .. import logger
from ..database_maintenance import MaintenanceError
from ..meili_sync import reconcile
from ..services.worker import CalibreTask
from ..task_progress import partial


class TaskReindexMeilisearch(CalibreTask):
    def __init__(self, action="sync", approved=None, on_finish=None):
        super().__init__("")
        self.action = action
        self.approved = approved
        self.on_finish = on_finish

    @property
    def name(self):
        return {"scan": "Scan Meilisearch", "rebuild": "Reindex Meilisearch",
                "repair": "Repair missing AI vectors"}.get(self.action, "Sync Meilisearch")

    @property
    def is_cancellable(self):
        return False

    def run(self, worker_thread):
        plan = None
        try:
            result, plan = reconcile(self.action, self.approved)
            self.message = ("Documents: {indexed}, uploaded: {uploaded}, removed: {removed}, "
                            "pending: {stale}, unknown: {unknown}").format(**result)
            if "aliases_changed" in result and "aliases_updated" in result:
                self.message += ", aliases pending: {aliases_changed}, aliases updated: {aliases_updated}".format(**result)
            if result.get("vector_status") in ("ok", "missing"):
                self.message += ", vectors: {embedded}, missing: {vector_missing}, repaired: {repaired}".format(**result)
            # A read-only inspection can succeed and still find a coverage gap.
            if self.action != "scan" and result.get("vector_status") in ("missing", "unavailable"):
                partial()
                self._handleError("AI vector coverage incomplete or unavailable")
            else:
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
