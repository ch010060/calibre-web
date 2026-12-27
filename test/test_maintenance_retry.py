"""Exercise a single retry against the existing isolated maintenance fixtures."""
import sqlite3
from contextlib import closing
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from cps import cli_param, creator_directory
from scripts import creator_maintenance

with NamedTemporaryFile() as mapping, patch.object(cli_param, "gd_path", mapping.name, create=True):
    from cps.tasks import maintenance_retry as retry
    from cps.tasks import thumbnail

if __package__:
    from . import (test_archive_replacement, test_cover_replacement, test_creator_backdrops,
                   test_creator_banners, test_creator_maintenance, test_creator_pixiv, test_creator_registration,
                   test_meili_sync)
else:
    import test_archive_replacement
    import test_cover_replacement
    import test_creator_backdrops
    import test_creator_banners
    import test_creator_maintenance
    import test_creator_pixiv
    import test_creator_registration
    import test_meili_sync


class MaintenanceRetryTest(TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(schedule_auto_maintenance=True, config_use_google_drive=False,
                                   schedule_generate_book_covers=True, config_content_thumbs_enabled=True,
                                   schedule_meilisearch_sync=True, config_meilisearch_enabled=True,
                                   config_meilisearch_host="local")

    def fixture(self, cls):
        fx = cls()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        return fx

    def execute(self, phase, guard=lambda: None):
        state, counts = retry.execute(phase, self.cfg, None, guard)
        self.assertTrue(all(type(value) is int for value in counts.values()))
        return state, counts

    def test_refuse_disabled_and_unrelated_tasks(self):
        self.cfg.schedule_meilisearch_sync = False
        self.cfg.config_content_thumbs_enabled = False
        self.cfg.schedule_generate_book_covers = False
        for name in ("covers", "pages", "search", "cache", "retention", "rebuild", "database", "unknown"):
            with self.subTest(phase=name), self.assertRaises(retry.MaintenanceError):
                self.execute(name)

    def test_pages_unchanged_then_replaced_then_unchanged(self):
        fx = self.fixture(test_archive_replacement.ArchiveReplacementTest)
        fx.replace(["red", "blue"])
        self.assertEqual(fx.generate(), (2, 0, 0))
        with patch.object(thumbnail.TaskGenerateContentThumbnails, "get_books_with_comic_archives",
                          return_value=[fx.book]), patch.object(thumbnail, "ensure_cover_thumbnail") as cover:
            self.assertEqual(self.execute("pages")[0], "unchanged")
            fx.replace(["blue", "red"])
            self.assertEqual(self.execute("pages")[1]["generated"], 2)
            self.assertEqual(self.execute("pages")[1]["generated"], 0)
            cover.assert_not_called()

    def test_cover_guard_stops_at_book_boundary(self):
        fx = self.fixture(test_cover_replacement.CoverReplacementTest)
        with patch.object(thumbnail.TaskGenerateCoverThumbnails, "get_books_with_covers", return_value=[fx.book]):
            self.assertEqual(self.execute("covers")[0], "unchanged")
            fx.replace("blue")
            with self.assertRaises(InterruptedError):
                self.execute("covers", Mock(side_effect=[None, InterruptedError]))
            self.assertEqual(self.execute("covers")[1]["generated"], 3)
            self.assertEqual(self.execute("covers")[1]["generated"], 0)

    def test_search_repairs_only_known_gap_and_skips_repeated_work(self):
        fx = self.fixture(test_meili_sync.MeiliSyncTest)
        service = fx.vectors()
        self.assertEqual(self.execute("search")[0], "unchanged")
        self.assertFalse(service.writes)
        service.gaps = {1: True}
        state, result = self.execute("search")
        self.assertEqual((state, result["repaired"], result["uploaded"], result["removed"]), ("ok", 1, 0, 0))
        service.writes.clear()
        self.assertEqual(self.execute("search")[0], "unchanged")
        service.gaps = dict.fromkeys(service.docs, True)
        self.assertEqual(self.execute("search")[1]["blocked"], 1)
        self.assertFalse(service.writes)

    def test_search_stale_documents_require_review(self):
        fx = self.fixture(test_meili_sync.MeiliSyncTest)
        service = fx.vectors()
        fx.sql("UPDATE books SET id=12 WHERE id=11")
        self.assertEqual(self.execute("search")[1]["blocked"], 1)
        self.assertFalse(service.writes)

    def test_search_does_not_expand_vector_repair_after_upload(self):
        fx = self.fixture(test_meili_sync.MeiliSyncTest)
        service = fx.vectors()
        fx.sql("UPDATE books SET title='updated' WHERE id=2")
        service.on_write = lambda: service.gaps.update(dict.fromkeys(service.docs, True))
        state, result = self.execute("search")
        self.assertEqual((state, result["uploaded"], result["repaired"]), ("partial", 1, 0))
        self.assertEqual(len(service.writes), 1)
        self.assertEqual([row["id"] for row in service.writes[0][1]], [2])

    def test_search_rechecks_plan_before_writing(self):
        fx = self.fixture(test_meili_sync.MeiliSyncTest)
        service = fx.vectors()
        service.gaps = {1: True}

        def guards():
            yield None
            service.gaps[2] = True
            yield None

        with self.assertRaisesRegex(retry.MaintenanceError, "changed"):
            self.execute("search", Mock(side_effect=guards()))
        self.assertFalse(service.writes)

    def test_coverage_only_reads_counts_and_has_no_cleanup_authority(self):
        fx = self.fixture(test_meili_sync.MeiliSyncTest)
        self.cfg.config_calibre_dir, self.cfg.config_calibre_uuid = str(fx.root), "demo"
        data = dict(covers=1, missing_covers=0, pages=3, missing_pages=1, bad_sources=0, bad_archives=0)
        with patch.object(retry.constants, "CACHE_DIR", str(fx.root)), \
                patch.object(retry.thumbnail_coverage, "maintain_cache", return_value=(data, "never")) as scan:
            guard = Mock()
            self.assertEqual(self.execute("coverage", guard), ("partial", data))
            scan.assert_called_once_with(str(fx.app), str(fx.root), "demo", str(fx.root), coverage_only=True,
                                         retry_guard=guard)

    def creator(self, fx, phase):
        self.cfg.config_calibre_dir = str(fx.root)
        with patch.object(creator_directory, "location", return_value=fx.catalog), \
                patch.object(retry.ub, "app_DB_path", str(fx.root / "app.db")):
            return self.execute("creator_" + phase)

    def test_creator_art_retry_does_not_prune_or_regenerate(self):
        for cls, name in ((test_creator_banners.CreatorBannersTest, "banners"),
                          (test_creator_backdrops.CreatorBackdropTests, "backdrops")):
            with self.subTest(name=name):
                fx = self.fixture(cls)
                fx.build()
                with closing(sqlite3.connect(fx.output)) as db, db:
                    db.execute("INSERT INTO " + name + "(key,fingerprint) VALUES ('orphan','test')")
                before = fx.output.stat().st_mtime_ns
                state, result = self.creator(fx, name)
                self.assertEqual((state, result["written"], result["removed"]), ("unchanged", 0, 0))
                self.assertEqual(before, fx.output.stat().st_mtime_ns)

    def test_pixiv_cooldown_is_not_bypassed(self):
        fx = self.fixture(test_creator_pixiv.PixivTests)
        with closing(sqlite3.connect(fx.cache)) as db, db:
            db.execute("CREATE TABLE retry(uid TEXT PRIMARY KEY,after_time INTEGER)")
            db.execute("INSERT INTO retry VALUES ('*',9999999999)")
        self.assertEqual(self.creator(fx, "pixiv")[0], "cooldown")
        self.assertFalse(fx.calls)

    def test_discovery_does_not_retire_photos(self):
        fx = self.fixture(test_creator_maintenance.CreatorMaintenanceTest)
        (fx.root / "metadata.db").touch()
        with patch.object(creator_directory, "sidecar", side_effect={"edits": fx.edits, "discovery": fx.state}.get), \
                patch.object(creator_maintenance, "recycle") as recycle, \
                patch.object(creator_maintenance, "discover", return_value={"paused": "reader"}), \
                patch.object(creator_maintenance, "register", return_value={}), \
                patch.object(creator_maintenance, "merge_counts", return_value={}), \
                patch.object(creator_maintenance, "foreground", return_value=None):
            self.assertEqual(self.creator(fx, "discovery")[0], "deferred")
            recycle.assert_not_called()

    def test_discovery_leaves_forced_rescans_and_retirement_to_daily_job(self):
        fx = self.fixture(test_creator_registration.RegistrationTest)
        fx.add(2, [(3, "Other")])
        creator_maintenance.discover(fx.catalog, fx.root, fx.state)
        fx.sync()
        with fx.db:
            fx.db.execute("UPDATE books SET uuid='' WHERE id=2")
        with closing(sqlite3.connect(fx.state)) as db, db:
            db.execute("CREATE TABLE rescan_requests(book INTEGER PRIMARY KEY, uuid TEXT)")
            db.execute("INSERT INTO rescan_requests VALUES (1, '1')")
        before = fx.edits.read_bytes()
        with patch.object(creator_directory, "sidecar", side_effect={"edits": fx.edits, "discovery": fx.state}.get), \
                patch.object(creator_maintenance, "refresh_sources", return_value={}), \
                patch.object(creator_maintenance, "_pause", return_value=None):
            self.assertEqual(self.creator(fx, "discovery")[0], "unchanged")
            with closing(sqlite3.connect(fx.state)) as db:
                self.assertEqual(db.execute("SELECT book FROM rescan_requests").fetchall(), [(1,)])
                self.assertEqual(db.execute("SELECT count(*) FROM discovery_books").fetchone(), (2,))
            self.assertIn("2", fx.read()["books"])
            daily = creator_maintenance.run_daily(fx.catalog, fx.root, fx.edits, fx.state, guard=lambda: None)
            self.assertEqual(daily["discovery"]["checked"], 1)
            self.assertEqual(daily["registration"]["removed"], 1)
            self.assertEqual(before, fx.edits.read_bytes())
