"""Synthetic admin health checks. No production services, live models or inference."""
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import call, patch

from cps import admin_health as health


class AdminHealthTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = self.root / "app.db"
        self.app.touch()
        self.meta = self.root / "metadata.db"
        self.meta.touch()
        self.config = SimpleNamespace(config_calibre_dir=str(self.root), config_meilisearch_enabled=True,
                                      config_meilisearch_host="http://search.invalid",
                                      ai_search_enabled=True, ai_embeddings_url="http://model.invalid/api/embed",
                                      ai_embeddings_model="embedding")
        self.target = health._Targets(str(self.app), str(self.meta), self.config.config_meilisearch_host,
                                     self.config.ai_embeddings_url, self.config.ai_embeddings_model,
                                     "https://catalogue.invalid")
        for attr in ("_last", "_started"):
            stub = patch.object(health, attr, None)
            stub.start()
            self.addCleanup(stub.stop)

    def test_only_admin_can_start_checks_and_receives_private_response(self):
        from flask import Flask
        from flask_login import LoginManager
        from cps import cli_param
        with patch.object(cli_param, "gd_path", str(self.root / "test.db"), create=True):
            from cps import admin

        app = Flask(__name__)
        app.config.update(TESTING=True, SECRET_KEY="test", PASSKEY_ORIGIN=self.target.origin)
        login = LoginManager(app)

        @login.request_loader
        def account(req):
            if "Role" in req.headers:
                return SimpleNamespace(is_authenticated=True, role_admin=lambda: req.headers["Role"] == "admin")

        app.add_url_rule("/admin/service-health", view_func=admin.service_health)
        client = app.test_client()
        with patch.object(admin.WorkerThread, "get_instance", return_value=SimpleNamespace(is_alive=lambda: True)), \
                patch.object(admin.ub, "app_DB_path", str(self.app), create=True), \
                patch.object(health, "status", return_value={"pending": True}) as probe:
            self.assertEqual(client.get("/admin/service-health").status_code, 401)
            self.assertEqual(client.get("/admin/service-health", headers={"Role": "reader"}).status_code, 403)
            probe.assert_not_called()
            response = client.get("/admin/service-health", headers={"Role": "admin", "Host": "other.invalid"})
            self.assertEqual(response.json, {"pending": True})
            self.assertTrue(response.cache_control.private and response.cache_control.no_store)
            probe.assert_called_once_with(admin.config, str(self.app), True, self.target.origin)

    def test_disabled_ai_and_shared_mount(self):
        self.config.ai_search_enabled = False
        with patch.object(health.threading, "Thread") as thread, \
                patch.object(health, "_service", return_value={"status": "available"}) as probe, \
                patch.object(health.shutil, "disk_usage", return_value=(100, 20, 80)) as usage:
            health.status(self.config, self.app, True)
            thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
            report = health.status(self.config, self.app, True)
            self.assertEqual(report["services"]["ollama"], "disabled")
            probe.assert_called_once_with(self.target.meili, "/health")
            self.assertEqual(len(report["disks"]), 1)
            usage.assert_called_once()

    def test_admin_calls_share_nonblocking_refresh_and_do_not_reuse_another_library(self):
        entered, release = threading.Event(), threading.Event()
        threads = []

        def delayed(target):
            threads.append(threading.current_thread())
            entered.set()
            release.wait(timeout=3)
            return "ok", "idle"

        def poll(alive=True):
            return health.status(self.config, self.app, alive)

        with patch.object(health, "_search", side_effect=delayed):
            try:
                start = time.monotonic()
                self.assertTrue(poll()["pending"])
                self.assertTrue(entered.wait(timeout=1))
                self.assertTrue(all(poll()["pending"] for _ in range(10)))
                self.assertLess(time.monotonic() - start, 2)
            finally:
                release.set()
                for thread in threads:
                    thread.join(timeout=2)
            self.assertEqual(len(threads), 1)
            result = poll(False)
            self.assertEqual(result["services"]["worker"], "error")
            self.assertEqual(result["services"]["ollama"], "idle")
            self.assertEqual(result["services"]["https"], "disabled")
            self.assertFalse(result["pending"] or result["stale"])
            self.assertNotIn(self.root.name, json.dumps(result))
            self.assertNotIn("invalid", json.dumps(result))
            self.assertEqual(poll()["services"]["worker"], "ok")
            self.assertEqual(len(threads), 1)
            with patch.object(health.threading, "Thread") as thread:
                with patch.object(health.time, "monotonic", return_value=time.monotonic() + 130):
                    stale = poll()
                    self.assertTrue(stale["pending"] and stale["stale"])
                    self.config.config_calibre_dir = str(self.root / "other")
                    self.assertIsNone(poll()["checked_at"])
                    thread.assert_called_once()

    def test_no_inference_and_independent_ollama_states(self):
        tags = {"models": [{"name": "embedding:latest"}]}
        empty = {"models": []}
        for installed, loaded, expected in [(tags, empty, "idle"), (tags, tags, "ok"), (empty, empty, "missing")]:
            with patch.object(health, "_service", side_effect=[OSError(), installed, loaded]) as probe:
                self.assertEqual(health._search(self.target), ("error", expected))
                self.assertEqual(probe.call_args_list[:2], [call(self.target.meili, "/health"),
                                                           call("http://model.invalid", "/api/tags")])
                if expected != "missing":
                    self.assertEqual(probe.call_args_list[-1], call("http://model.invalid", "/api/ps"))
        with patch.object(health, "_service", side_effect=[{"status": "available"}, OSError()]):
            self.assertEqual(health._search(self.target), ("ok", "error"))
        with patch.object(health, "_service") as probe:
            self.assertEqual(health._search(self.target._replace(meili="")), ("disabled", "disabled"))
            probe.assert_not_called()

    def test_https_uses_served_chain_and_configured_host(self):
        tls = health._empty()["tls"]
        with patch.object(health.http.client, "HTTPSConnection") as connect:
            client = connect.return_value
            client.sock.getpeercert.return_value = {"notAfter": "Dec 31 23:59:59 2099 GMT"}
            client.getresponse.return_value.status = 200
            self.assertEqual(health._https(self.target, tls), "ok")
            connect.assert_called_once_with("catalogue.invalid", None, timeout=health._TIMEOUT)
            client.request.assert_called_once_with("HEAD", "/login")
            self.assertTrue(tls["expires_at"].startswith("2099-12-31"))
            client.connect.side_effect = health.ssl.SSLCertVerificationError()
            self.assertEqual(health._https(self.target, tls), "error")
        for days, code, state in [(7, 200, "error"), (14, 200, "warn"), (20, 502, "error"), (30, 200, "ok")]:
            with patch.object(health, "_service", return_value=(time.time() + days * 86400 + 60, code)):
                self.assertEqual(health._https(self.target, tls), state)
                self.assertEqual(tls["days"], days)

    def test_no_redirect_or_credentials(self):
        with patch.object(health.http.client, "HTTPConnection") as connect:
            client = connect.return_value
            client.getresponse.return_value.status = 302
            with self.assertRaises(ValueError):
                health._service(self.target.meili, "/health")
            client.request.assert_called_once_with("GET", "/health")
            client.close.assert_called_once()
            with self.assertRaises(ValueError):
                health._service("http://name:password@service.invalid", "/health")
            connect.assert_called_once()
        self.assertEqual(health._https(self.target._replace(origin="http://catalogue.invalid"),
                                       health._empty()["tls"]), "error")

    def test_renewal_and_expiry_are_independent_and_do_not_expose_logs(self):
        path = self.root / "check.log"
        local = self.root / ".admin-health.json"
        local.write_text(json.dumps({"tls_log": str(path)}), encoding="utf-8")
        tls = health._empty()["tls"]
        verified = "HTTPS chain and certificate verified"
        for age, text, state in [(0, verified, "ok"), (27, verified, "warn"), (0, "failed private", "error")]:
            stamp = datetime.fromtimestamp(time.time() - age * 3600, timezone.utc)
            path.write_text(stamp.isoformat() + " " + text, encoding="utf-8")
            with patch.object(health, "_service", return_value=(time.time() + 86400 * 90, 200)):
                self.assertEqual(health._https(self.target, tls), "ok")
                self.assertEqual(tls["renewal"], state)
                self.assertEqual(tls["renewal_at"], stamp.isoformat())
                self.assertNotIn("private", json.dumps(tls))
                self.assertNotIn(str(self.root), json.dumps(tls))

    def test_missing_mount_cannot_be_reported_as_parent_disk(self):
        with patch.object(health.shutil, "disk_usage") as usage:
            self.assertEqual(health._disk("library", self.root / "missing")["state"], "missing")
            with patch.object(Path, "resolve", return_value=Path("/Volumes/disconnected/lib/metadata.db")), \
                    patch.object(Path, "is_file", return_value=True), \
                    patch.object(Path, "is_mount", lambda p: str(p) == "/"):
                self.assertEqual(health._disk("library", self.meta)["state"], "missing")
            usage.assert_not_called()
            for free, state in [(30, "ok"), (20, "warn"), (10, "warn"), (5, "error")]:
                usage.return_value = (100 * 1024 ** 3, 0, free * 1024 ** 3)
                row = health._disk("library", self.meta)
                self.assertEqual(row["state"], state)
                self.assertEqual(row["used_pct"], 100 - free)
