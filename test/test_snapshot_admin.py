"""Exercise the admin confirmation and restart boundary without touching a real server."""
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch, Mock

from flask import Flask
from flask_login import LoginManager
import cps

with NamedTemporaryFile() as gd, patch.object(cps.cli_param, "gd_path", gd.name, create=True):
    from cps import admin, snapshot_admin as api


class SnapshotAdminTest(TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.testing = True
        login = LoginManager(app)
        app.add_url_rule("/snapshots", "admin.snapshots_api", admin.snapshots_api, methods=["GET", "POST"])

        @login.request_loader
        def user(req):
            uid = int(req.headers.get("Account", 1))
            return SimpleNamespace(id=uid, is_authenticated=True, role_admin=lambda: uid != 3)

        self.client = app.test_client()
        self.conf = SimpleNamespace(config_calibre_dir="library", config_calibre_uuid="uuid",
                                    schedule_auto_maintenance=True, config_use_google_drive=False)
        self.server = Mock(restore_ticket=None)
        self.label = "20261216T010000Z-0000000001"
        self.backend = Mock()
        self.backend.preview.side_effect = lambda *args: dict(ready=True, fingerprint="verified", skipped=3)
        self.backend.last_result.return_value = None
        self.backend.queue_restore.return_value = "restart"
        self.scheduler = Mock()
        for obj in (patch.multiple(api, web_server=self.server, config=self.conf, snapshot_restore=self.backend,
                                   _approvals={}, use_APScheduler=True),
                    patch.object(api.WorkerThread, "_instance", None),
                    patch.object(api.BackgroundScheduler, "_instance", self.scheduler),
                    patch.object(api.ub, "app_DB_path", "isolated.db")):
            obj.start()
            self.addCleanup(obj.stop)

    def post(self, action, uid=1, **kwargs):
        return self.client.post("/snapshots", json=dict(action=action, id=self.label, **kwargs),
                                headers={"Account": str(uid)})

    def test_history_and_pins(self):
        self.assertEqual(self.post("preview", 3).status_code, 403)
        with patch.object(api.snapshots, "list_snapshots", return_value=[]) as listing:
            result = self.client.get("/snapshots")
            self.assertIn("no-store", result.headers["Cache-Control"])
            self.assertTrue(result.json["automatic"])
            listing.assert_called_once()
        with patch.object(api.snapshots, "set_pin") as pin:
            self.assertEqual(self.post("pin", pinned="false").status_code, 400)
            self.assertEqual(self.post("pin", pinned=True).status_code, 200)
            pin.assert_called_once_with("isolated.db", "uuid", self.label, True)

    def test_explicit_owner_confirmation(self):
        preview = self.post("preview").json
        self.assertNotIn("fingerprint", preview)
        token = preview["token"]
        self.assertEqual(self.post("restore", token=token).status_code, 409)
        self.assertEqual(self.post("restore", 2, token=token, confirm=True).status_code, 409)
        self.backend.queue_restore.assert_not_called()
        self.assertEqual(self.post("restore", token=token, confirm=True).status_code, 202)
        self.backend.queue_restore.assert_called_once_with("isolated.db", "library", "uuid", self.label, "verified")
        self.server.request_restore.assert_called_once_with("restart")
        self.assertEqual(self.post("restore", token=token, confirm=True).status_code, 409)

    def test_fail_closed(self):
        with patch.object(api.time, "monotonic", return_value=0):
            old = self.post("preview").json["token"]
        with patch.object(api.time, "monotonic", return_value=601):
            self.assertEqual(self.post("restore", token=old, confirm=True).status_code, 409)
        token = self.post("preview").json["token"]
        with patch.object(api.WorkerThread, "_instance", Mock()):
            self.assertEqual(self.post("restore", token=token, confirm=True).json["error"], "busy")
        self.backend.queue_restore.assert_not_called()
        self.backend.preview.side_effect = lambda *args: dict(ready=False, reason="added", fingerprint="value")
        self.assertNotIn("token", self.post("preview").json)
        self.server.wsgiserver = None
        self.assertEqual(self.post("preview").json["error"], "unsupported")

    def test_failed_restart_disarms_request(self):
        self.server.request_restore.side_effect = RuntimeError("not available")
        token = self.post("preview").json["token"]
        self.assertEqual(self.post("restore", token=token, confirm=True).status_code, 503)
        self.scheduler.scheduler.resume.assert_called_once()
        self.backend.cancel_pending.assert_called_once()

    def test_restart_after_queued_work_still_arms_restore(self):
        from cps import server
        instance = Mock(restore_ticket="approved", restart=True)
        instance._get_args_for_reloading.return_value = ["python", "cps.py"]
        worker = Mock()
        worker.queue.unfinished_tasks = 1
        with patch.object(api.WorkerThread, "_instance", worker), \
                patch.object(server.os, "execve", side_effect=SystemExit) as replace, self.assertRaises(SystemExit):
            server.WebServer.start(instance)
        worker.queue.join.assert_called_once()
        self.assertEqual(replace.call_args.args[2]["CW_RESTORE_TICKET"], "approved")
