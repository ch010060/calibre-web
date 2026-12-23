"""Isolated paired SQLite snapshots and the daily report contract."""
from contextlib import closing
from datetime import date, timedelta
import sqlite3
from unittest import TestCase
from unittest.mock import patch

if __package__:
    from . import test_database_maintenance, test_daily_snapshot
else:
    import test_database_maintenance
    import test_daily_snapshot

from cps import database_maintenance as dbm, snapshots
from cps.tasks import catalog_changes as changes, maintenance_history


class CatalogChangesTest(TestCase):
    def setUp(self):
        self.case = case = test_database_maintenance.DatabaseMaintenanceTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.enable_daily()
        self.app, _, self.library = case.args
        self.execute("""
            ALTER TABLE books ADD COLUMN uuid TEXT;
            UPDATE books SET uuid='book-' || id;
            CREATE TABLE books_languages_link(book INTEGER, lang_code INTEGER);
            CREATE TABLE languages(id INTEGER, lang_code TEXT);
            INSERT INTO languages VALUES (1, 'zho'), (2, 'jpn');
            INSERT INTO books_languages_link VALUES (1, 1);
            CREATE TABLE books_tags_link(book INTEGER, tag INTEGER);
            CREATE TABLE tags(id INTEGER, name TEXT);
            INSERT INTO tags VALUES (1, 'private'), (2, 'other');
            INSERT INTO books_tags_link VALUES (1, 1), (2, 1);
            CREATE TABLE data(book INTEGER, format TEXT, name TEXT, uncompressed_size INTEGER);
            INSERT INTO data VALUES (2, 'CBZ', 'private', 25);
        """)
        active = patch.object(maintenance_history, "_latest", None)
        active.start()
        self.addCleanup(active.stop)

    def execute(self, sql):
        with closing(sqlite3.connect(self.case.catalog)) as db, db:
            db.executescript(sql)

    def day(self, ago, failed=False):
        result, _ = dbm.maintain(*self.case.args, "daily")
        result.update(time=(date.today() - timedelta(days=ago)).isoformat() + " 04:00:00",
                      errors=["search/offline"] if failed else [], steps=[], running=False)
        if not failed:
            changes.record(self.app, self.library, self.case.catalog, result)
        maintenance_history._store((self.app, self.library), result)
        return result

    def test_stable_pair_does_not_reopen_catalog_or_create_duplicate(self):
        first = self.day(1)
        self.assertEqual(first["backup_status"], "created")
        self.assertEqual(first["backup_snapshot"], first["backup"])
        self.assertEqual(first["catalog_changes"], {"status": "baseline"})
        with patch.object(changes, "_catalog", side_effect=AssertionError("should reuse verification")):
            same = self.day(0)
        self.assertEqual(same["backup_status"], "verified_unchanged")
        self.assertEqual(same["backup_snapshot"], first["backup"])
        self.assertNotIn("backup", same)
        self.assertTrue(same["backup_verified_at"])
        self.assertEqual(same["catalog_changes"], dict(status="ok", since=first["time"][:10],
                                                       added=0, removed=0, languages=0, tags=0, sources=0))
        self.assertEqual(set(same["disk_free"]), {"app", "library"})
        self.assertTrue(all(isinstance(n, int) for n in same["disk_free"].values()))

    def test_skips_failed_days_and_compares_by_uuid_even_on_same_day_retry(self):
        first = self.day(3)
        self.execute("UPDATE books_languages_link SET lang_code=2; UPDATE tags SET name='renamed' WHERE id=1;")
        self.day(2, failed=True)
        self.execute("UPDATE data SET uncompressed_size=64; UPDATE books SET uuid='replacement' WHERE id=3;")
        for _ in range(2):
            stats = self.day(0)["catalog_changes"]
            self.assertEqual(stats, dict(status="ok", since=first["time"][:10],
                                         added=1, removed=1, languages=1, tags=2, sources=1))
            self.assertNotIn("private", str(stats))

    def test_invalid_pair_is_replaced_but_not_used_for_comparison(self):
        first = self.day(1)
        path = snapshots.snapshot_folder(self.app, first["backup"]) / "metadata.db"
        with path.open("ab") as target:
            target.write(b"damaged")
        with self.assertLogs(changes.__name__, level="WARNING"):
            new = self.day(0)
        self.assertTrue(new["backup_previous_invalid"])
        self.assertEqual(new["backup_status"], "created")
        self.assertEqual(new["catalog_changes"], {"status": "unavailable"})

    def test_missing_or_cross_library_baseline_is_never_reported_as_zero(self):
        prior = self.day(2)
        self.execute("UPDATE books SET uuid='new-uuid' WHERE id=3")
        now = self.day(1)
        with patch.object(changes.shutil, "disk_usage", side_effect=OSError), \
                patch.object(maintenance_history, "history", return_value=[prior]), \
                self.assertLogs(changes.__name__, level="WARNING"):
            for library, label in (("wrong", prior["backup"]), (self.library, "20261223T040000Z-0000000000")):
                row = {"time": now["time"], "backup_snapshot": now["backup"]}
                prior["backup_snapshot"] = label
                changes.record(self.app, library, self.case.catalog, row)
                self.assertNotIn("disk_free", row)
                self.assertEqual(row["catalog_changes"], {"status": "unavailable"})


class ReportTest(TestCase):
    def setUp(self):
        self.case = test_daily_snapshot.DailySnapshotTest()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def test_disabled_maintenance_is_not_a_failed_backup(self):
        self.case.config.schedule_auto_maintenance = False
        self.case.task.start(None)
        self.assertEqual(self.case.task.latest["backup_status"], "skipped")
        self.assertNotIn("backup_verified_at", self.case.task.latest)

    def test_database_failure_is_explicit_without_false_verification(self):
        with patch.object(dbm, "maintain", side_effect=dbm.MaintenanceError("backup")):
            self.case.task.start(None)
        report = self.case.task.latest
        self.assertEqual(report["backup_status"], "failed")
        self.assertNotIn("backup_verified_at", report)
        self.assertNotIn("catalog_changes", report)

    def test_later_failure_does_not_hide_verified_backup_or_advance_catalog_baseline(self):
        result = dict(rows=0, backup_status="verified_unchanged", backup_snapshot="pair",
                      backup_verified_at="2026-12-23 04:00:04")
        with patch.object(dbm, "maintain", return_value=(result, None)), \
                patch.object(test_daily_snapshot.daily, "maintain_cache", side_effect=OSError):
            self.case.task.start(None)
        report = self.case.task.latest
        self.assertEqual(report["backup_status"], "verified_unchanged")
        self.assertEqual(report["backup_verified_at"], result["backup_verified_at"])
        self.assertNotIn("catalog_changes", report)
