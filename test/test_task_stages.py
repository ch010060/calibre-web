"""Progress from isolated maintenance runs, with no external services or live data."""
from contextlib import closing
import sqlite3
from unittest import TestCase
from unittest.mock import Mock, patch

from cps import task_progress

if __package__:
    from . import test_daily_snapshot, test_database_maintenance, test_library_cache, test_meili_sync
else:
    import test_daily_snapshot
    import test_database_maintenance
    import test_library_cache
    import test_meili_sync

from cps import cache_maintenance as cache, database_maintenance as dbm, meili_sync
from cps.services.worker import STAT_FAIL
from cps.tasks import daily_maintenance as daily


class StageTest(TestCase):
    def fixture(self, case):
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def watch(self):
        tracker = task_progress.Progress()
        self.addCleanup(tracker.finish, tracker.enter(), "done")
        listener = patch.object(tracker, "update", wraps=tracker.update)
        self.addCleanup(listener.stop)
        return listener.start().call_args_list

    def test_daily_search_outage_keeps_cache_work_and_skips_retention(self):
        case = self.fixture(test_daily_snapshot.DailySnapshotTest())
        case.config.config_meilisearch_enabled = True
        case.config.config_meilisearch_host = "http://example.invalid"
        with patch.object(daily.maintenance_history, "_store"), \
                patch.object(meili_sync, "reconcile", side_effect=OSError()):
            case.task.start(None)
        self.assertEqual(case.task.state, "partial")
        steps = case.task.tracker.snapshot(False)["steps"]
        self.assertEqual([(row["name"], row["state"]) for row in steps], [
            ("database", "done"), ("search", "failed"), ("cache", "done"),
            ("covers", "done"), ("pages", "done"), ("coverage", "done"), ("retention", "skipped")])
        self.assertTrue(all(row["duration_ms"] >= 0 for row in steps))
        self.assertEqual(case.order, ["backup", "cache", "covers", "pages", "coverage"])

    def test_stop_is_not_a_completed_step(self):
        case = self.fixture(test_daily_snapshot.DailySnapshotTest())
        with patch.object(daily.maintenance_history, "_store"):
            case.task.start("stop")
        self.assertEqual(case.task.state, "stopped")
        last = case.task.tracker.snapshot(False)["steps"][-1]
        self.assertEqual((last["name"], last["state"]), ("covers", "stopped"))

    def test_valid_existing_covers_are_processed_even_if_no_new_cover_was_generated(self):
        case = self.fixture(test_daily_snapshot.DailySnapshotTest())
        child = Mock(stat=STAT_FAIL, generated=0, skipped=2, failed=1)
        with patch.object(daily.maintenance_history, "_store"), \
                patch.object(daily, "TaskGenerateCoverThumbnails", return_value=child):
            case.task.start(None)
        self.assertEqual(case.task.state, "partial")
        steps = {row["name"]: row["state"] for row in case.task.tracker.snapshot(False)["steps"]}
        self.assertEqual(steps["covers"], "partial")
        self.assertEqual(steps["pages"], "done")
        self.assertEqual(steps["retention"], "skipped")

    def test_meili_batches_wait_for_service_then_verify(self):
        case = self.fixture(test_meili_sync.MeiliSyncTest())
        events = self.watch()
        with patch.object(meili_sync, "_CHUNK", 3):
            meili_sync.reconcile("sync")
        waits = [event for event in events if event.args[0] == "wait_index"]
        self.assertEqual(len(waits), len(case.service.writes))
        self.assertEqual([event.args[1] for event in waits if event.args[2] == 11], [0, 3, 6, 9])
        checked = [event.args[1] for event in events
                   if event.args[0] == "verify_index" and event.args[3] == "documents"]
        self.assertEqual(checked, [0, 3, 6, 9, 11])
        self.assertEqual(events[-1].args[4]["uploaded"], 11)

    def test_backup_reports_both_databases_and_checksums(self):
        case = self.fixture(test_database_maintenance.DatabaseMaintenanceTest())
        events = self.watch()
        dbm.maintain(*case.args, "backup")
        for name in ("copy_app", "copy_catalog"):
            self.assertTrue(any(label == name and done == total and unit == "db_pages"
                                for (label, done, total, unit, _), _ in events))
        self.assertEqual(sum(label == "hash_file" and done == total and unit == "bytes"
                             for (label, done, total, unit, _), _ in events), 2)

    def test_cache_reports_missing_files_and_actual_removals(self):
        case = self.fixture(test_library_cache.CacheTest())
        with closing(sqlite3.connect(case.catalog)) as conn, conn:
            conn.execute("UPDATE books SET has_cover=1")
            conn.execute("INSERT INTO data VALUES (1, 'CBZ', 'sample')")
        events = self.watch()
        with patch.object(cache.TaskGenerateContentThumbnails, "_first_reader_archive", return_value=None):
            _, plan = cache.maintain_cache(*case.args)
        for name in ("scan_covers", "scan_pages"):
            self.assertTrue(any(event.args[:4] == (name, 1, 1, "books") and event.args[4]["failed"] == 1
                                for event in events))
        cache.maintain_cache(*case.args, approved=plan)
        self.assertEqual(events[-1].args[4]["removed"], 3)
        self.assertTrue(case.live.exists())
