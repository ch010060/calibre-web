"""Exercise intake receipts against the same synthetic index as daily sync."""
from unittest import TestCase
from unittest.mock import patch

import test_meili_sync as fixtures
from cps import meili_sync as sync


class IntakeSearchTest(TestCase):
    def setUp(self):
        self.catalog = fixtures.MeiliSyncTest()
        self.addCleanup(self.catalog.doCleanups)
        self.catalog.setUp()
        self.service = self.catalog.vectors()
        self.batches = []
        request = self.service.request

        def batch_request(method, url, **args):
            params = args.get("params", {})
            if "ids" not in params:
                return request(method, url, **args)
            self.assertEqual((method, url), ("GET", self.service.host + self.service.prefix + "/documents"))
            self.assertEqual(params["retrieveVectors"], "true")
            keys = list(map(int, params["ids"].split(",")))
            self.assertEqual(params["limit"], len(keys))
            self.batches.append(keys)
            docs = [self.service.vector_row(k) for k in reversed(keys) if k in self.service.docs]
            return fixtures.SimpleNamespace(status_code=200, json=lambda: dict(total=len(docs), results=docs))

        self.service.request = batch_request

    def test_only_intake_ids_read_after_upload_and_repair(self):
        self.catalog.sql("INSERT INTO books VALUES (12, 'new')")
        self.catalog.sql("UPDATE books SET title='new title' WHERE id=1")
        self.service.gaps = {2: True, 3: False}
        self.service.stuck = {3}
        rows = {1: {"pages": 5}, 2: {}, 3: {}, 12: {}}
        _, plan = sync.reconcile()
        result, _ = sync.reconcile("sync", approved=plan, intake=rows)
        self.assertEqual((result["uploaded"], result["repaired"]), (2, 1))
        self.assertEqual(rows[1]["pages"], 5)
        self.assertEqual([row["index"] for row in rows.values()], ["ok"] * 4)
        self.assertEqual([row["vector"] for row in rows.values()], ["ok", "ok", "missing", "ok"])
        self.service.gaps.clear()
        self.service.writes.clear()
        self.assertEqual(self.batches, [[1, 2, 12]])
        self.batches.clear()
        self.service.vector_reads = 0
        with patch.object(sync._Index, "snapshot", autospec=True, side_effect=sync._Index.snapshot) as reads:
            sync.reconcile("sync", intake={1: {}, 12: {}})
        self.assertEqual(reads.call_count, 1)
        self.assertEqual(self.batches, [[1, 12]])
        self.assertEqual(self.service.vector_reads, 0)
        self.assertFalse(self.service.writes)

    def test_full_count_does_not_certify_manual_missing_or_stale_vectors(self):
        original = self.service.vector_row

        def read(key):
            row = original(key)
            if key == 1:
                row["_vectors"]["ollama"]["regenerate"] = False
            elif key == 2:
                row["_vectors"]["ollama"]["embeddings"] = []
            elif key == 3:
                row["title"] = "stale"
            elif key == 4:
                del row["_vectors"]
            return row

        rows = {key: {} for key in range(1, 6)}
        with patch.object(self.service, "vector_row", read):
            sync.reconcile("sync", intake=rows)
        self.assertEqual([r["vector"] for r in rows.values()],
                         ["manual", "missing", "stale", "unavailable", "ok"])
        self.assertEqual(rows[3]["index"], "stale")
        self.assertEqual(rows[4]["index"], "ok")
        self.assertFalse(self.service.writes)

    def test_scan_is_read_only_and_batch_failure_keeps_index(self):
        rows = {1: {}, 2: {}}
        result, plan = sync.reconcile()
        with patch.object(self.service, "vector_row", side_effect=OSError):
            self.assertEqual(sync.reconcile("scan", intake=rows), (result, plan))
        self.assertEqual(rows, dict.fromkeys((1, 2), dict(index="ok", vector="unavailable")))
        self.assertFalse(self.service.writes)

    def test_partial_outage_does_not_lose_neighboring_batches(self):
        self.catalog.sql("WITH RECURSIVE seq(n) AS (VALUES(12) UNION ALL SELECT n+1 FROM seq WHERE n<70) "
                         "INSERT INTO books SELECT n, 'new' FROM seq")
        sync.reconcile("sync")
        self.service.writes.clear()
        original = self.service.vector_row

        def fail_middle_batch(key):
            if key == 40:
                raise OSError("service")
            return original(key)

        rows = {key: {} for key in range(1, 71)}
        with patch.object(self.service, "vector_row", fail_middle_batch):
            sync.reconcile("sync", intake=rows)
        self.assertEqual([len(batch) for batch in self.batches], [32, 32, 6])
        self.assertEqual([r["vector"] for r in rows.values()], ["ok"] * 32 + ["unavailable"] * 32 + ["ok"] * 6)
        self.assertTrue(all(r["index"] == "ok" for r in rows.values()))
        self.assertFalse(self.service.writes)

    def test_ignored_writes_keep_actual_document_outcomes(self):
        self.catalog.sql("INSERT INTO books VALUES (12, 'new')")
        self.catalog.sql("UPDATE books SET title='new title' WHERE id=1")
        self.service.ignored = True
        rows = {1: {}, 2: {}, 12: {}}
        with self.assertRaisesRegex(sync.MaintenanceError, "verify"):
            sync.reconcile("sync", intake=rows)
        self.assertEqual([r["index"] for r in rows.values()], ["stale", "ok", "missing"])
        self.assertNotIn("ok", [r["vector"] for r in rows.values()])

    def test_ambiguous_disabled_and_offline_are_distinct(self):
        self.service.settings.clear()
        rows = {1: {}}
        sync.reconcile("sync", intake=rows)
        self.assertEqual(rows[1], dict(index="ok", vector="unavailable"))
        sync.config.ai_search_enabled = False
        sync.reconcile("sync", intake=rows)
        self.assertEqual(rows[1], dict(index="ok", vector="disabled"))
        with patch.object(sync._Index, "snapshot", side_effect=OSError), self.assertRaises(OSError):
            sync.reconcile("sync", intake=rows)
        self.assertEqual(rows[1], dict(index="unavailable", vector="unavailable"))
        self.assertFalse(self.service.writes)
