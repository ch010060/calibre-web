"""Admin confirmation and queue tests use an in-memory service and synthetic users."""
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager

import cps

with NamedTemporaryFile() as gd, patch.object(cps.cli_param, "gd_path", gd.name, create=True):
    from cps import admin, schedule, search_cache, tasks_status
    from cps.tasks import library_maintenance, meilisearch_index, search_maintenance as jobs


class SearchCacheAdmin(TestCase):
    def test_admin_only_cache_commands_and_live_stats(self):
        app = Flask(__name__)
        app.secret_key = "test"
        login = LoginManager(app)

        @login.request_loader
        def account(req):
            return SimpleNamespace(is_authenticated=True, role_admin=lambda: req.headers.get("Role") == "admin")

        app.add_url_rule("/cache", view_func=admin.search_cache_action, methods=["POST"])
        app.add_url_rule("/monitor", view_func=tasks_status.monitor)
        worker = SimpleNamespace(tasks=[], is_alive=lambda: True)
        client = app.test_client()
        headers = {"Role": "admin"}
        info = dict(hits=5, misses=2, warm_status="ok")
        with patch.object(tasks_status.WorkerThread, "get_instance", return_value=worker), \
                patch.object(tasks_status.task_monitor, "scope", return_value=("test", "test")), \
                patch.object(tasks_status.maintenance_history, "history", return_value=[]), \
                patch.object(search_cache, "stats", return_value=info) as stats, \
                patch.object(search_cache, "clear") as clear, patch.object(search_cache, "warm_async") as warm:
            self.assertEqual(client.post("/cache", json={"action": "warm"}).status_code, 403)
            self.assertEqual(client.post("/cache", json={"action": "clear"}).status_code, 403)
            self.assertNotIn("search_cache", client.get("/monitor?live=1").json)
            self.assertNotIn("search_cache", client.get("/monitor?recent=1", headers=headers).json)
            self.assertEqual(client.post("/cache", json=["clear"], headers=headers).status_code, 400)
            self.assertEqual(client.post("/cache", json={"action": "invalid"}, headers=headers).status_code, 400)
            stats.assert_not_called()
            clear.assert_not_called()
            warm.assert_not_called()
            response = client.get("/monitor?live=1", headers=headers)
            self.assertTrue(response.cache_control.no_store)
            self.assertEqual(response.json["search_cache"], info)
            for action in ("warm", "clear"):
                self.assertEqual(client.post("/cache", json={"action": action}, headers=headers).json, info)
            info["warm_status"] = "disabled"
            self.assertEqual(client.post("/cache", json={"action": "warm"}, headers=headers).status_code, 409)
            clear.assert_called_once_with()
            warm.assert_called_once_with()


class SearchJobs(TestCase):
    def test_standalone_schedule_warms_once_without_warming_manual_or_edit_sync(self):
        scheduled = next(factory() for factory, name, _ in schedule.get_scheduled_tasks(False)
                         if name == "sync Meilisearch index")
        scheduled.scheduled = True  # Set by BackgroundScheduler for cron and immediate jobs.
        with patch.object(schedule.search_warmup, "warm_async") as warm:
            jobs.SearchMaintenance("scan").start(None)
            jobs.SearchMaintenance("sync").start(None)
            jobs.request_sync()
            self.queue.pop().start(None)
            warm.assert_not_called()
            scheduled.start(None)
            warm.assert_called_once_with()

    def setUp(self):
        self.conf = SimpleNamespace(config_meilisearch_enabled=True, config_meilisearch_host="http://example.invalid",
                                    config_use_google_drive=False, schedule_meilisearch_sync=True,
                                    schedule_generate_book_covers=False, schedule_generate_series_covers=False,
                                    config_content_thumbs_enabled=False)
        self.queue = []
        self.result = dict(library=9, indexed=12, embedded=12, missing=0, changed=0, uploaded=0, removed=0,
                           stale=2, unknown=1, needs_confirmation=True)
        self.calls = []

        def service(action, plan):
            self.calls.append((action, plan))
            return self.result.copy(), "server-side-plan" if action == "scan" else None

        for ctx in (
            patch.object(schedule, "config", self.conf),
            patch.object(jobs, "config", self.conf),
            patch.object(jobs, "search_panel", library_maintenance.Panel(jobs.SearchMaintenance, jobs._PROTECTED)),
            patch.object(meilisearch_index, "reconcile", side_effect=service),
            patch.object(library_maintenance.WorkerThread, "add", side_effect=lambda user, task: self.queue.append(task))
        ):
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_daily_toggle(self):
        def daily():
            return [factory() for factory, name, _ in schedule.get_scheduled_tasks(False) if "Meilisearch" in name]

        self.assertEqual(len(daily()), 1)
        daily()[0].start(None)
        self.assertEqual(self.calls, [("sync", None)])
        self.assertTrue(jobs.search_panel.last["needs_confirmation"])
        self.assertIsNone(jobs.search_panel.approval)
        for field, value in (("schedule_meilisearch_sync", False), ("config_meilisearch_enabled", False),
                             ("config_use_google_drive", True), ("config_meilisearch_host", "")):
            with patch.object(self.conf, field, value):
                self.assertEqual(daily(), [])

    def test_queued_edits_and_change_during_upload(self):
        for _ in range(5):
            self.assertTrue(jobs.request_sync())
        self.assertEqual(len(self.queue), 1)
        job = self.queue.pop()
        request = meilisearch_index.reconcile

        def edit_during_sync(*args):
            jobs.request_sync()
            jobs.request_sync()
            return request(*args)

        with patch.object(meilisearch_index, "reconcile", side_effect=edit_during_sync):
            job.start(None)
        self.assertEqual(len(self.queue), 1)
        self.queue.pop().start(None)
        self.assertFalse(self.queue)
        self.assertEqual(self.calls, [("sync", None), ("sync", None)])

    def test_offline_followed_by_daily_retry(self):
        jobs.request_sync()
        with patch.object(meilisearch_index, "reconcile", side_effect=OSError()):
            self.queue.pop().start(None)
        self.assertEqual(jobs.search_panel.last["error"], "unavailable")
        jobs.SearchMaintenance().start(None)
        self.assertNotIn("error", jobs.search_panel.last)

    def test_read_only_findings_and_incomplete_repairs_are_distinct(self):
        self.result.update(embedded=8, vector_missing=1, repaired=0, vector_status="missing")
        for action, state in (("scan", "done"), ("repair", "partial"), ("sync", "partial")):
            task = jobs.SearchMaintenance(action)
            task.start(None)
            self.assertEqual(task.state, state)
            self.assertEqual(jobs.search_panel.last["vector_missing"], 1)
        self.result.update(embedded=9, vector_missing=0, repaired=1, vector_status="ok")
        task = jobs.SearchMaintenance("repair")
        task.start(None)
        self.assertEqual(task.state, "done")
        self.assertEqual(jobs.search_panel.last["repaired"], 1)

    def test_confirm_is_scoped_and_single_use(self):
        app = Flask(__name__)
        app.secret_key = "test"
        login = LoginManager(app)

        @login.request_loader
        def account(req):
            uid = int(req.headers.get("Account", 1))
            return SimpleNamespace(id=uid, name=str(uid), is_authenticated=True, role_admin=lambda: uid != 3)

        app.add_url_rule("/sync", "admin.search_maintenance", admin.search_maintenance, methods=["GET", "POST"])
        client = app.test_client()
        self.assertEqual(client.post("/sync", json={"action":"sync"}).status_code, 409)
        self.assertEqual(client.get("/sync", headers={"Account":"3"}).status_code, 403)
        self.assertEqual(client.post("/sync", json={"action": "repair"}).status_code, 409)
        for action in ("sync", "rebuild", "repair"):
            response = client.post("/sync", json={"action":"scan"})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json["task_id"], str(self.queue[-1].id))
            self.queue.pop().start(None)
            data = client.get("/sync")
            self.assertIsNone(data.json["task_id"])
            self.assertNotIn("server-side-plan", data.get_data(as_text=True))
            body = dict(action=action, confirm=True, token=data.json["token"])
            self.assertEqual(client.post("/sync", json=body, headers={"Account":"2"}).status_code, 409)
            self.assertEqual(client.post("/sync", json=body).status_code, 202)
            self.queue.pop().start(None)
            self.assertEqual(self.calls[-1], (action, "server-side-plan"))
            self.assertEqual(client.post("/sync", json=body).status_code, 409)

    def test_alias_error_codes_reach_manual_preview_and_monitor(self):
        for reason in ("alias_offline", "alias_pending", "alias_verify"):
            with self.subTest(reason=reason), patch.object(meilisearch_index, "reconcile",
                    side_effect=meilisearch_index.MaintenanceError(reason)):
                task = jobs.SearchMaintenance()
                task.start(None)
                self.assertEqual(task.error, "search/" + reason)
                self.assertEqual(jobs.search_panel.last["error"], reason)
                self.assertIsNone(jobs.search_panel.approval)

    def test_alias_only_preview_and_sync_keep_counts_separate(self):
        user = patch.object(library_maintenance, "current_user", SimpleNamespace(name="demo"))
        user.start()
        self.addCleanup(user.stop)
        self.result.update(indexed=9, embedded=9, stale=0, unknown=0, needs_confirmation=False,
                           aliases_changed=2, aliases_updated=0)
        panel = jobs.search_panel
        self.assertTrue(panel.enqueue("scan", owner=1))
        scan = self.queue.pop()
        scan.start(None)
        self.assertIn("aliases pending: 2", scan.message)
        self.assertEqual(panel.last["changed"], 0)
        self.result.update(aliases_changed=0, aliases_updated=2)
        self.assertTrue(panel.enqueue("sync", owner=1, payload=dict(token=panel.approval["token"], confirm=True)))
        sync = self.queue.pop()
        sync.start(None)
        self.assertEqual(self.calls[-1], ("sync", "server-side-plan"))
        self.assertIn("aliases updated: 2", sync.message)
        self.assertEqual(panel.last["uploaded"], 0)
