"""Worker lifecycle, timing, visibility and restart-safe telemetry."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_babel import Babel
import cps

with NamedTemporaryFile() as gd, patch.object(cps.cli_param, "gd_path", gd.name, create=True):
    from cps import task_monitor as journal, task_progress as progress, tasks_status as status
    from cps.services import worker
    from cps.tasks import maintenance, library_maintenance
    from cps.tasks.read import TaskRead


class Work(worker.CalibreTask):
    name = "Synthetic"
    is_cancellable = True

    def run(self, callback):
        callback(self)
        self._handleSuccess()


class TaskMonitorTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "app.db"
        self.db.touch()
        self.scope = str(self.db), "demo"
        setting = patch.object(journal, "scope", return_value=self.scope)
        setting.start()
        self.addCleanup(setting.stop)
        self.owner = SimpleNamespace(id=2, name="one", role_admin=lambda: False)
        self.admin = SimpleNamespace(id=1, name="admin", role_admin=lambda: True)

    def item(self, task=None, hidden=False):
        task = task or Work("private text")
        task.scope, task.account = self.scope, self.owner.id
        return worker.QueuedTask(1, self.owner.name, datetime.now(), task, hidden)

    def test_cancel_before_dequeue_does_not_kill_worker_at_cleanup(self):
        alive, entered, release, finished = (Event() for _ in range(4))
        alive.set()
        jobs = [Work(str(i)) for i in range(23)]

        def run(job, thread):
            if job is jobs[0]:
                entered.set()
                release.wait(5)
            job._handleSuccess()
            if job is jobs[-1]:
                finished.set()

        with patch.object(worker.WorkerThread, "_instance", None), patch.object(Work, "run", run), \
                patch.object(worker, "_get_main_thread", return_value=SimpleNamespace(is_alive=alive.is_set)):
            thread = worker.WorkerThread.get_instance()
            try:
                for job in jobs:
                    thread.add(None, job)
                self.assertTrue(entered.wait(3))
                self.assertTrue(thread.end_task(str(jobs[1].id)))
                self.assertFalse(thread.end_task(jobs[1].id))
                self.assertTrue(thread.end_task(jobs[0].id))
                self.assertEqual("stopping", jobs[0].state)
                release.set()
                self.assertTrue(finished.wait(5))
                self.assertTrue(thread.is_alive())
                self.assertEqual("stopped", jobs[0].state)
                self.assertEqual("cancelled", jobs[1].state)
                self.assertIsNone(jobs[1].start_time)
                self.assertTrue(all(job.state == "done" for job in jobs[2:]))
                self.assertFalse(thread.end_task(jobs[-1].id))
                for _ in range(23):
                    thread.add("one", TaskRead("read", "sample"))
                self.assertEqual(20, sum(i.task.activity for i in thread.tasks))
            finally:
                release.set()
                alive.clear()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(23, len(journal.history(self.admin)))

    def test_failure_and_elapsed_time_are_final(self):
        item = self.item()
        item.task.queued_tick = 10
        self.assertIsNone(journal.snapshot(item)["elapsed_ms"])

        def fail(task):
            task.progress = .37
            task._handleError("private failure")

        with patch.object(worker.time, "monotonic", side_effect=[17, 17.015]):
            item.task.start(fail)
        item.task.start(self.fail)
        row = journal.snapshot(item)
        self.assertEqual(("failed", 37, 7000, 15), tuple(row[k] for k in ("state", "progress", "queue_ms", "elapsed_ms")))
        self.assertEqual("980 ms", status.format_runtime(timedelta(milliseconds=980)))

    def test_child_progress_eta_and_phase_boundary(self):
        item = self.item()

        def inner(task):
            progress.report("pages", 0, 20, "pages")
            self.assertIsNone(journal.snapshot(item)["eta_ms"])
            now[0] += 4
            progress.report("pages", 5, 20, "pages", generated=3, skipped=2)
            row = journal.snapshot(item)
            self.assertEqual((25, 12000), (row["progress"], row["eta_ms"]))
            now[0] += 6
            self.assertIsNone(journal.snapshot(item)["eta_ms"])

        def outer(task):
            progress.phase("pages")
            Work("child").start(inner)
            progress.phase("search")
            progress.report("waiting")
            self.assertIsNone(journal.snapshot(item)["progress"])
            progress.partial()
            task._handleError("partial")

        now = [10]
        with patch.object(progress, "monotonic", side_effect=lambda: now[0]):
            item.task.start(outer)
        row = journal.snapshot(item)
        self.assertEqual("partial", row["state"])
        self.assertEqual(3, row["steps"][0]["counts"]["generated"])
        self.assertEqual(5, row["steps"][0]["samples"][0]["done"])
        self.assertEqual(10000, row["steps"][0]["duration_ms"])
        self.assertEqual("partial", row["steps"][1]["state"])

    def test_history_interruption_limits_privacy_and_scope(self):
        item = self.item()
        journal.record(item, starting=True)
        self.assertEqual("interrupted", journal.history(self.owner)[0]["state"])
        item.task.start(lambda job: job._handleError("sensitive failure"))
        journal.record(item)
        for excluded in (self.item(hidden=True), self.item(TaskRead("secret", "sample"))):
            journal.record(excluded)
        records = journal.history(self.owner)
        self.assertEqual(["failed"], [row["state"] for row in records])
        self.assertNotIn("sensitive", str(records))
        self.assertNotIn("private text", str(records))
        with patch.object(self.owner, "id", 3):
            self.assertFalse(journal.history(self.owner))
            self.assertFalse(journal.visible(item, self.owner))
        with patch.object(item.task, "account", None):
            self.assertFalse(journal.visible(item, self.owner))
        with patch.object(journal, "scope", return_value=(str(self.db), "other")):
            self.assertFalse(journal.history(self.admin))
            self.assertFalse(journal.visible(item, self.admin))
        with patch.object(journal, "_LIMIT", 2):
            for _ in range(3):
                journal.record(self.item(), starting=True)
            self.assertEqual(2, len(journal.history(self.admin)))

    def test_library_switch_rejects_waiting_jobs_and_releases_panels(self):
        db_item = self.item(maintenance.TaskDatabaseMaintenance("cleanup", 2, dict(plan="old")))
        panel = library_maintenance.Panel(library_maintenance.CacheMaintenance, ())
        with patch.object(worker.WorkerThread, "add", side_effect=lambda user, task: journal.bind(task, user)):
            self.assertTrue(panel.enqueue("scan"))
        cache_item = self.item(panel.active)
        with patch.object(maintenance, "_running", db_item.task), patch.object(maintenance, "_last"), \
                patch.object(maintenance, "_scan"), patch.object(maintenance, "_approval"), \
                patch.object(journal, "scope", return_value=(str(self.db), "new")):
            for item in (db_item, cache_item):
                with patch.object(item.task, "run") as run:
                    item.task.start(None, queued_item=item)
                    run.assert_not_called()
                self.assertEqual("failed", item.task.state)
                journal.record(item)
            self.assertFalse(journal.history(self.admin))
            self.assertIsNone(maintenance._running)
            self.assertIsNone(maintenance._approval)
            self.assertIsNone(db_item.task.approval)
            self.assertIsNone(panel.active)
        self.assertEqual(["failed", "failed"], [r["state"] for r in journal.history(self.admin)])

    def test_history_failure_is_nonfatal(self):
        item = self.item()
        with patch.object(journal.maintenance_history, "_file", side_effect=OSError), self.assertLogs(journal._log):
            item.task.start(lambda job: None, queued_item=item)
            journal.record(item)
            self.assertEqual("done", item.task.state)
            self.assertEqual([], journal.history(self.admin))

    def test_monitor_separates_live_history_and_activity(self):
        item, live, system = self.item(), self.item(), self.item()
        system.task.system = True
        item.task.start(lambda job: None)
        journal.record(item)
        journal.record(live, starting=True)
        thread = SimpleNamespace(tasks=[item, live, system, self.item(hidden=True), self.item(TaskRead("read", "sample"))],
                                 is_alive=lambda: True)
        app = Flask(__name__)
        Babel(app)
        with patch.object(status, "current_user", self.owner), patch.object(worker.WorkerThread, "get_instance",
                                                                           return_value=thread):
            with app.test_request_context("/"):
                response = status.monitor.__wrapped__()
                self.assertTrue(response.cache_control.no_store)
                data = response.get_json()
                self.assertEqual([2, 1, 1, 0], [len(data[k]) for k in ("tasks", "activities", "history", "daily")])
                self.assertFalse(any(r["cancellable"] for r in data["tasks"]))
            with app.test_request_context("/?recent=1"):
                data = status.monitor.__wrapped__().get_json()
                self.assertEqual([2, 1, 0], [len(data[k]) for k in ("tasks", "activities", "history")])
            with app.test_request_context("/?live=1"):
                data = status.monitor.__wrapped__().get_json()
                self.assertEqual(["queued"], [r["state"] for r in data["tasks"]])
                self.assertFalse(data["history"] or data["activities"])

    def test_maintenance_attempts_are_admin_only_and_opt_in(self):
        from scripts.maintenance_events import Journal
        Journal(*self.scope, "tags").finish("unchanged", {"written": 0})
        app = Flask(__name__)
        thread = SimpleNamespace(tasks=[], is_alive=lambda: True)
        with patch.object(worker.WorkerThread, "get_instance", return_value=thread):
            for user, url in ((self.owner, "/?maintenance=1"), (self.admin, "/")):
                with patch.object(status, "current_user", user), app.test_request_context(url):
                    self.assertNotIn("maintenance", status.monitor.__wrapped__().get_json())
            with patch.object(status, "current_user", self.admin), app.test_request_context("/?maintenance=1"):
                response = status.monitor.__wrapped__()
                self.assertTrue(response.cache_control.no_store)
                self.assertEqual(response.get_json()["maintenance"]["tags"][0]["counts"], {"written": 0})
