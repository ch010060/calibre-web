"""The search model is warmed independently of any user's query."""
import threading
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import cps

with NamedTemporaryFile() as gd, patch.object(cps.cli_param, "gd_path", gd.name, create=True):
    from cps import schedule, search_warmup as warm


class SearchWarmupTest(TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(config_meilisearch_enabled=True, config_meilisearch_host="http://search.invalid",
                                   ai_search_enabled=True, ai_embeddings_url="http://example.invalid/api/embed",
                                   ai_embeddings_model="test-model", ai_embedder_name="local")
        self.http = Mock()
        self.http.get.return_value.json.return_value = {
            "local": {"source": "ollama", "model": "test-model", "url": self.cfg.ai_embeddings_url}}
        self.http.post.return_value.json.return_value = {"embeddings": [[1.0]]}
        for mock in (patch.object(warm.meili, "app_config", self.cfg), patch.object(warm.meili, "requests", self.http),
                     patch.object(warm, "_status", "never"), patch.object(warm, "_warm_at", None),
                     patch.object(warm, "_RETRY_SECONDS", 0)):
            mock.start()
            self.addCleanup(mock.stop)

    def run_warmup(self):
        previous = self.http.post.call_count
        with patch.object(warm.threading, "Thread") as thread:
            self.assertTrue(warm.warm_async())
            thread.return_value.start.assert_called_once_with()
            self.assertEqual(self.http.post.call_count, previous)
            self.assertEqual(warm.stats()["warm_status"], "running")
            thread.call_args.kwargs["target"]()
        return warm.stats()

    def test_legacy_and_current_payload_only_warm_selected_model(self):
        for endpoint, field, response in (("embed", "input", {"embeddings": [[1.0]]}),
                                          ("embeddings", "prompt", {"embedding": [1.0]})):
            self.cfg.ai_embeddings_url = "http://example.invalid/api/" + endpoint
            self.http.get.return_value.json.return_value["local"]["url"] = self.cfg.ai_embeddings_url
            self.http.post.return_value.json.return_value = response
            self.http.post.reset_mock()
            state = self.run_warmup()
            self.assertEqual(state["warm_status"], "ok")
            self.assertGreater(state["warm_at"], 0)
            self.http.post.assert_called_once()
            args, kwargs = self.http.post.call_args
            self.assertEqual(args[0], self.cfg.ai_embeddings_url)
            self.assertEqual(kwargs["json"], {"model": "test-model", "keep_alive": "24h", field: "Calibre-Web"})
            self.assertFalse(kwargs["allow_redirects"])

    def test_disabled_or_unmatched_never_posts(self):
        for option in ("config_meilisearch_enabled", "ai_search_enabled", "ai_embeddings_url"):
            with patch.object(self.cfg, option, None):
                self.assertFalse(warm.warm_async())
                self.assertEqual(warm.stats()["warm_status"], "disabled")
        self.http.get.assert_not_called()
        self.http.get.return_value.json.return_value["local"]["model"] = "other"
        self.assertEqual(self.run_warmup()["warm_status"], "failed")
        self.http.post.assert_not_called()

    def test_retry_and_failure_do_not_leave_running_state(self):
        self.http.post.side_effect = [TimeoutError(), self.http.post.return_value]
        self.assertEqual(self.run_warmup()["warm_status"], "ok")
        self.http.post.side_effect = None
        self.http.post.return_value.json.return_value = {"embeddings": [[]]}
        self.assertEqual(self.run_warmup()["warm_status"], "failed")
        self.assertEqual(self.http.post.call_count, 4)
        with patch.object(warm.threading.Thread, "start", side_effect=RuntimeError):
            self.assertFalse(warm.warm_async())
        self.assertEqual(warm.stats()["warm_status"], "failed")

    def test_simultaneous_requests_only_schedule_one_worker(self):
        ready, release = threading.Event(), threading.Event()
        current = []

        def wait(*args, **kwargs):
            current.append(threading.current_thread())
            ready.set()
            release.wait(3)
            return self.http.post.return_value

        self.http.post.side_effect = wait
        try:
            self.assertTrue(warm.warm_async())
            self.assertTrue(ready.wait(2))
            self.assertFalse(warm.warm_async())
        finally:
            release.set()
            for thread in current:
                thread.join(3)
        self.assertEqual(warm.stats()["warm_status"], "ok")
        self.http.post.assert_called_once()

    def test_startup_independent_of_optional_scheduler(self):
        with patch.object(schedule, "BackgroundScheduler", return_value=None), patch.object(warm, "warm_async") as run:
            schedule.register_startup_tasks()
        run.assert_called_once_with()
