"""Administrative maintenance controls must fail closed and never replay the daily chain."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from werkzeug.exceptions import BadRequest, Conflict, ServiceUnavailable

from scripts import maintenance_events as events


class ControlTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.app = self.root / "app.db"
        self.app.touch()
        self.scope = self.app, "lib"

    def test_per_library_pause_has_version_expiration_and_safe_resume(self):
        initial = events.control(*self.scope)
        self.assertFalse(events._path(self.app).exists())
        self.assertFalse(events.change_pause(self.app, "other", initial["version"], 60))
        self.assertTrue(events.change_pause(*self.scope, initial["version"], 15))
        self.assertTrue(events.control(*self.scope)["paused_until"])
        self.assertFalse(events.control(self.app, "other")["paused_until"])
        self.assertFalse(events.change_pause(*self.scope, initial["version"], 0))
        with patch.object(events.time, "time", return_value=4102444800):
            self.assertIsNone(events.control(*self.scope)["paused_until"])
        version = events.control(*self.scope)["version"]
        self.assertTrue(events.change_pause(*self.scope, version, 0))
        self.assertIsNone(events.control(*self.scope)["paused_until"])
        self.assertEqual(self.app.stat().st_size, 0)

    def test_retry_latest_failure_only_and_never_automatic_cleanup(self):
        daily = dict(id="d", state="partial", steps=[dict(name=k, state=s) for k, s in (
            ("pages", "failed"), ("database", "failed"), ("retention", "failed"),
            ("creator_pixiv", "cooldown"), ("search", "ok"), ("coverage", "partial"))])
        jobs = dict(daily=[daily], retry=[], tags=[])
        self.assertEqual(events.retryable(jobs), [dict(phase=p, attempt="d") for p in ("pages", "coverage")])
        jobs["retry"] = [dict(id="r1", parent="d", phase="pages", state="unchanged"),
                         dict(id="r2", parent="d", phase="coverage", state="deferred")]
        self.assertEqual(events.retryable(jobs), [dict(phase="coverage", attempt="r2")])
        jobs["daily"].insert(0, dict(id="new", state="ok", steps=[]))
        self.assertEqual(events.retryable(jobs), [])

    def setup_worker(self):
        from cps.tasks import maintenance_controls as ctrl
        self.ctrl = ctrl
        self.web = Flask(__name__)
        self.cfg = SimpleNamespace(config_calibre_uuid="lib", config_calibre_dir=str(self.root),
                                   schedule_auto_maintenance=True, schedule_daily_paused=False,
                                   config_use_google_drive=False, schedule_start_time=4, schedule_duration=30,
                                   config_content_thumbs_enabled=True)
        with sqlite3.connect(self.root / "metadata.db") as db:
            db.executescript("CREATE TABLE library_id(uuid); INSERT INTO library_id VALUES ('lib');"
                             "CREATE TABLE books(id); INSERT INTO books VALUES (1);")
        with sqlite3.connect(self.app) as db:
            db.execute("CREATE TABLE settings(config_calibre_dir, config_calibre_uuid)")
            db.execute("INSERT INTO settings VALUES (?, 'lib')", (str(self.root.resolve()),))
        for ctx in (patch.object(ctrl, "config", self.cfg), patch.object(ctrl.ub, "app_DB_path", self.app),
                    patch.object(ctrl.intake_status, "pressure", return_value=None),
                    patch.object(ctrl, "current_user", SimpleNamespace(name="admin")),
                    patch.object(ctrl, "_active", None), patch.object(ctrl.intake_status, "foreground", return_value=None)):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.job = events.Journal(*self.scope, "daily")
        self.job.begin("pages")
        self.job.finish("partial", {}, last_state="failed")
        self.post = dict(action="retry", phase="pages", attempt=self.job.row["id"])

    def request(self, data):
        with self.web.test_request_context("/", method="POST", json=data):
            return self.ctrl.endpoint()

    def test_double_click_and_stale_request_are_rejected(self):
        self.setup_worker()
        with patch.object(self.ctrl.WorkerThread, "add") as add:
            self.assertEqual(self.request(self.post)[1], 202)
            with self.assertRaises(Conflict):
                self.request(self.post)
            task = add.call_args.args[1]
            with patch.object(self.ctrl, "_execute", return_value=("unchanged", {"generated": 0})) as execute:
                task.start(None)
                execute.assert_called_once()
                self.assertEqual(execute.call_args.args[0], "pages")
            with self.assertRaises(Conflict):
                self.request(self.post)
            add.assert_called_once()
        retry, = events.recent(*self.scope, "retry")
        self.assertEqual((retry["parent"], retry["phase"], retry["state"]), (self.post["attempt"], "pages", "unchanged"))
        self.assertEqual(len(events.recent(*self.scope, "daily")), 1)

    def test_disabled_busy_invalid_and_paused_are_rejected(self):
        self.setup_worker()
        with patch.object(self.ctrl.WorkerThread, "add") as add:
            for data in (dict(self.post, phase="cleanup"), dict(self.post, phase=[]),
                         dict(action="pause", minutes=-1), dict(action="resume")):
                with self.assertRaises(BadRequest):
                    self.request(data)
            self.cfg.schedule_daily_paused = True
            with self.assertRaises(Conflict):
                self.request(self.post)
            self.cfg.schedule_daily_paused = False
            with patch.object(self.ctrl.intake_status, "foreground", return_value="reading"), self.assertRaises(Conflict):
                self.request(self.post)
            payload = dict(action="pause", minutes=15, version=events.control(*self.scope)["version"])
            self.request(payload)
            with self.assertRaises(Conflict):
                self.request(payload)
            with self.assertRaises(Conflict):
                self.request(self.post)
            add.assert_not_called()

    def test_new_daily_run_while_queued_invalidates_retry(self):
        self.setup_worker()
        with patch.object(self.ctrl.WorkerThread, "add") as add, patch.object(self.ctrl, "_execute") as execute:
            self.request(self.post)
            events.Journal(*self.scope, "daily").finish("ok", {})
            add.call_args.args[1].start(None)
            self.assertIsNone(self.ctrl._active)
            execute.assert_not_called()

    def test_swapped_catalog_and_concurrent_job_cannot_run(self):
        self.setup_worker()
        with patch.object(self.ctrl.WorkerThread, "add") as add, patch.object(self.ctrl, "_execute") as execute:
            self.request(self.post)
            with self.ctrl.intake_status.worker_lock(self.app):
                add.call_args.args[1].start(None)
            execute.assert_not_called()
            self.request(self.post)
            with sqlite3.connect(self.root / "metadata.db") as db:
                db.execute("UPDATE library_id SET uuid='other'")
            add.call_args.args[1].start(None)
            execute.assert_not_called()
            retry, = events.recent(*self.scope, "retry")
            self.assertEqual(retry["state"], "failed")
            with self.assertRaises(Conflict):
                self.request(self.post)
            self.assertEqual(self.request(dict(self.post, attempt=retry["id"]))[1], 202)

    def test_unreadable_receipt_does_not_allow_an_old_retry(self):
        self.setup_worker()
        with sqlite3.connect(events._path(self.app)) as db:
            db.execute("INSERT INTO attempts SELECT library, 'retry', 'corrupt', started, '{' FROM attempts")
        with patch.object(self.ctrl.WorkerThread, "add") as add, self.assertRaises(ServiceUnavailable):
            self.request(self.post)
        add.assert_not_called()

    def test_worker_rechecks_resources_after_queue(self):
        self.setup_worker()
        with patch.object(self.ctrl.WorkerThread, "add") as add, patch.object(self.ctrl, "_execute") as execute:
            self.request(self.post)
            with patch.object(self.ctrl.intake_status, "foreground", return_value="reading"):
                add.call_args.args[1].start(None)
            execute.assert_not_called()
        retry, = events.recent(*self.scope, "retry")
        self.assertEqual((retry["state"], retry["reason"]), ("deferred", "reading"))
        self.assertIsNone(self.ctrl._active)
