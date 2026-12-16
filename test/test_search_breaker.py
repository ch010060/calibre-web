"""State and concurrency tests without network access or real sleeps."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from cps import search_breaker as cb


class CircuitTest(TestCase):
    def setUp(self):
        self.now = 100.0
        clock = patch.object(cb, "monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.meili = cb.Circuit((15, 30, 60, 120))

    def test_backoff_caps_and_resets(self):
        circuit = self.meili
        stale = circuit.admit(None)
        self.assertTrue(circuit.fail(stale))
        for delay in (15, 30, 60, 120, 120):
            self.assertEqual(circuit.snapshot(), dict(state="open", retry_after=delay))
            self.now += delay - 0.25
            self.assertIsNone(circuit.admit(None))
            self.now += 0.25
            self.assertEqual(circuit.snapshot()["state"], "ready")
            self.assertIsNone(circuit.admit(lambda: False))
        self.now += 120
        token = circuit.admit(lambda: True)
        self.assertIsNotNone(token)
        self.assertFalse(circuit.fail(stale))
        self.assertEqual(circuit.snapshot()["state"], "closed")
        self.assertTrue(circuit.fail(token))
        self.assertEqual(circuit.snapshot()["retry_after"], 15)

    def test_one_recovery_probe_and_no_blocking_other_readers(self):
        entered, release = Event(), Event()

        def slow():
            entered.set()
            return release.wait(3)

        self.meili.fail(self.meili.admit(None))
        self.now += 15
        with ThreadPoolExecutor(max_workers=2) as pool:
            probe = pool.submit(self.meili.admit, slow)
            try:
                self.assertTrue(entered.wait(1))
                self.assertEqual(self.meili.snapshot()["state"], "half_open")
                other = Mock()
                self.assertIsNone(pool.submit(self.meili.admit, other).result(timeout=1))
                other.assert_not_called()
            finally:
                release.set()
            self.assertIsNotNone(probe.result())
        self.assertEqual(self.meili.snapshot()["state"], "closed")

    def test_exception_releases_probe(self):
        self.meili.fail(self.meili.admit(None))
        self.now += 15
        self.assertIsNone(self.meili.admit(Mock(side_effect=TimeoutError)))
        self.assertEqual(self.meili.snapshot(), dict(state="open", retry_after=30))

    def test_ai_needs_two_consecutive_failures_and_is_scoped_to_model(self):
        cfg = SimpleNamespace(config_meilisearch_host="http://circuit.test", ai_embeddings_model="first")
        ai = cb.ai(cfg)
        token = ai.admit(None)
        self.assertFalse(ai.fail(token))
        ai.success(token)
        self.assertFalse(ai.fail(token))
        self.assertTrue(ai.fail(token))
        state = cb.snapshot(cfg)
        self.assertEqual(state['ai'], dict(state="open", retry_after=30))
        self.assertEqual(state['meili']['state'], 'closed')
        self.assertNotIn(cfg.config_meilisearch_host, str(state))
        cfg.ai_embeddings_model = "next"
        self.assertEqual(cb.snapshot(cfg)['ai']['state'], 'closed')
        self.now += 30
        self.assertIsNotNone(ai.admit(lambda: True))
