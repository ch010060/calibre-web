"""Daily batch state is independent of Calibre timestamps and index availability."""
from contextlib import closing
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image
from cps import fs
from cps.database_maintenance import MaintenanceError
from cps.tasks.intake import Batch


class IntakeTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = self.root / "app.db"
        self.app.touch()
        self.db = db = sqlite3.connect(self.root / "metadata.db")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE library_id(uuid);
            INSERT INTO library_id VALUES ('lib');
            CREATE TABLE books(id INTEGER PRIMARY KEY, uuid, path, has_cover);
            CREATE TABLE data(book, format, name, uncompressed_size);
            CREATE TABLE custom_columns(id, label, datatype);
            INSERT INTO custom_columns VALUES (7,'pages','int');
            CREATE TABLE custom_column_7(book, value);
        """)
        self.add(10)
        initial = self.plan()
        self.assertFalse(initial.items)
        self.assertEqual(initial.finish(lambda: None)["baseline"], 1)

    def add(self, book, fmt="CBZ"):
        self.db.execute("INSERT INTO books VALUES (?,?,'.',1)", (book, str(book)))
        self.db.execute("INSERT INTO data VALUES (?,?,?,4)", (book, fmt, str(book)))
        self.db.execute("INSERT INTO custom_column_7 VALUES (?,2)", (book,))
        self.db.commit()
        path = self.root / (str(book) + "." + fmt.lower())
        path.write_bytes(b"data")
        return path

    def plan(self):
        return Batch(self.app, self.root, "lib")

    def complete(self, batch):
        for row in batch.items.values():
            row.update(index="ok", vector="ok", cover="ok")
            if row["fmt"] == "cbz":
                row["thumbnails"] = "ok"
            if row["check_archive"]:
                row.update(archive="ok", pages=2, size=4, pages_status="ok", size_status="ok",
                           thumbnails="ok", sha256="a" * 64)

    def test_noop_replacement_and_id_reuse(self):
        self.add(2)
        self.add(3, "PDF")
        batch = self.plan()
        self.assertEqual(set(batch.items), {2, 3})
        self.assertEqual(batch.items[2]["expected_pages"], 2)
        self.assertFalse(batch.items[3]["check_archive"])
        self.complete(batch)
        result = batch.finish(lambda: None)
        self.assertEqual((result["new"], result["ok"]), (2, 2))
        stamp = batch.path.stat().st_mtime_ns
        self.assertEqual(self.plan().finish(lambda: None)["checked"], 0)
        self.assertEqual(batch.path.stat().st_mtime_ns, stamp)
        (self.root / "2.cbz").write_bytes(b"diff")
        self.db.execute("UPDATE books SET uuid='replacement' WHERE id=3")
        self.db.commit()
        batch = self.plan()
        self.assertTrue(batch.items[2]["check_archive"])
        self.assertEqual(batch.items[2]["previous_sha256"], "a" * 64)
        self.assertEqual(batch.items[3]["kind"], "new")

    def test_retry_search_and_correct_metadata_without_decoding_again(self):
        self.add(1)
        batch = self.plan()
        self.complete(batch)
        batch.items[1]["vector"] = "unavailable"
        report = batch.finish(lambda: None)
        self.assertEqual(report["issues"], 1)
        retry = self.plan()
        self.assertEqual(retry.items[1]["batch"], report["batch"])
        self.assertFalse(retry.items[1]["check_archive"])
        self.complete(retry)
        self.assertEqual(retry.finish(lambda: None)["ok"], 1)
        self.db.execute("UPDATE custom_column_7 SET value=4 WHERE book=1")
        self.db.commit()
        batch = self.plan()
        self.assertFalse(batch.items[1]["check_archive"])
        self.complete(batch)
        self.assertEqual(batch.finish(lambda: None)["issues"], 1)
        self.db.execute("UPDATE custom_column_7 SET value=2 WHERE book=1")
        self.db.commit()
        batch = self.plan()
        self.complete(batch)
        self.assertEqual(batch.finish(lambda: None)["ok"], 1)

    def test_baseline_origin_survives_metadata_corrections_until_replacement(self):
        from cps.intake_dashboard import report
        self.db.execute("ALTER TABLE books ADD COLUMN title TEXT")
        self.db.execute("ALTER TABLE books ADD COLUMN timestamp TEXT")
        for pages in (3, 2):
            with self.db:
                self.db.execute("UPDATE custom_column_7 SET value=?", (pages,))
            batch = self.plan()
            self.complete(batch)
            batch.finish(lambda: None)
            self.assertTrue(report(self.app, self.root, "lib")["baseline"])
        (self.root / "10.cbz").write_bytes(b"diff")
        batch = self.plan()
        self.complete(batch)
        batch.items[10].update(sha256="b" * 64, reused=False)
        batch.finish(lambda: None)
        self.assertFalse(report(self.app, self.root, "lib")["baseline"])

    def test_history_tracks_imports_not_metadata_and_freezes_superseded_receipts(self):
        source = self.add(1)
        self.add(2)
        batch = self.plan()
        self.complete(batch)
        batch.items[2].update(archive="crc", bad_page=2)
        batch.finish(lambda: None)
        with closing(sqlite3.connect(batch.path)) as db:
            def history():
                return db.execute("SELECT batch,book,kind,receipt FROM intake_history "
                                  "WHERE library='lib' ORDER BY batch,book").fetchall()

            initial = [(batch.batch, book, "new", None) for book in (1, 2)]
            self.assertEqual(history(), initial)
            with self.db:
                self.db.execute("UPDATE custom_column_7 SET value=3 WHERE book IN (10,1)")
            more = self.plan()
            self.complete(more)
            more.finish(lambda: None)
            self.assertEqual(history(), initial)
            source.write_bytes(b"same")
            moved = self.plan()
            self.complete(moved)
            moved.items[1]["reused"] = True
            moved.finish(lambda: None)
            self.assertEqual(history(), initial)
            source.write_bytes(b"edit")
            with self.db:
                self.db.execute("DELETE FROM books WHERE id=2")
            changed = self.plan()
            self.complete(changed)
            changed.items[1]["sha256"] = "b" * 64
            changed.finish(lambda: None)
            first, second, third = history()
            self.assertEqual(json.loads(first[3])["history_end"], "replaced")
            self.assertEqual(json.loads(second[3])["history_end"], "removed")
            self.assertEqual(json.loads(second[3])["bad_page"], 2)
            self.assertEqual(third, (changed.batch, 1, "source", None))
            with self.db:
                self.db.execute("UPDATE books SET uuid='new' WHERE id=1")
            new = self.plan()
            self.complete(new)
            new.finish(lambda: None)
            self.assertEqual(json.loads(history()[-2][3])["history_end"], "removed")
            self.assertEqual(history()[-1], (new.batch, 1, "new", None))

    def test_history_migration_and_retry_keep_the_original_batch(self):
        self.add(1)
        batch = self.plan()
        self.complete(batch)
        batch.items[1]["index"] = "unavailable"
        batch.finish(lambda: None)
        self.app = self.root / "legacy.db"
        self.app.touch()
        with closing(sqlite3.connect(self.root / ".legacy.db.intake.db")) as db:
            db.execute("ATTACH DATABASE ? AS fixture", (str(batch.path),))
            db.execute("CREATE TABLE intake (library,book,signature,receipt,PRIMARY KEY(library,book))")
            with db:
                db.execute("INSERT INTO intake SELECT * FROM fixture.intake")
            for _ in range(2):
                again = self.plan()
                self.complete(again)
                again.items[1]["index"] = "unavailable"
                again.finish(lambda: None)
                self.assertEqual(db.execute("SELECT batch FROM intake_history").fetchall(), [(batch.batch,)])
            stamp = again.path.stat().st_mtime_ns
            again = self.plan()
            self.complete(again)
            again.items[1]["index"] = "unavailable"
            again.finish(lambda: None)
            self.assertEqual(again.path.stat().st_mtime_ns, stamp)
            fixed = self.plan()
            self.complete(fixed)
            fixed.finish(lambda: None)
            row = json.loads(db.execute("SELECT receipt FROM intake WHERE book=1").fetchone()[0])
            self.assertEqual((row["batch"], row["checked_at"]), (batch.batch, fixed.batch))
            self.assertEqual(db.execute("SELECT batch FROM intake_history").fetchall(), [(batch.batch,)])

    def test_history_bounds_whole_batches_and_never_evicts_live_receipts(self):
        with patch("cps.tasks.intake.HISTORY_BATCHES", 2):
            for first in (1, 3, 5):
                self.add(first)
                self.add(first + 1)
                batch = self.plan()
                self.complete(batch)
                batch.finish(lambda: None)
        with closing(sqlite3.connect(batch.path)) as db:
            self.assertEqual(db.execute("SELECT book FROM intake_history ORDER BY book").fetchall(),
                             [(3,), (4,), (5,), (6,)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM intake").fetchone(), (7,))

    def test_manual_retry_rechecks_corrupt_pages_within_same_batch(self):
        self.add(1)
        batch = self.plan()
        self.complete(batch)
        batch.items[1].update(archive="crc", bad_page=2)
        batch.finish(lambda: None)
        with closing(sqlite3.connect(batch.path)) as db:
            with db:
                row = json.loads(db.execute("SELECT receipt FROM intake WHERE book=1").fetchone()[0])
                row.update(retry=True, retry_requested=True)
                db.execute("UPDATE intake SET receipt=? WHERE book=1", (json.dumps(row),))
            retry = self.plan()
            self.assertTrue(retry.items[1]["check_archive"])
            self.complete(retry)
            retry.finish(lambda: None)
            row = json.loads(db.execute("SELECT receipt FROM intake WHERE book=1").fetchone()[0])
            self.assertEqual(db.execute("SELECT batch FROM intake_history").fetchall(), [(batch.batch,)])
            self.assertEqual(row["checked_at"], retry.batch)
            self.assertFalse(row["retry"])
            self.assertNotIn("retry_requested", row)
            self.assertNotIn("bad_page", row)

    def test_resume_only_completed_archives_with_unchanged_identity(self):
        files = {book: self.add(book) for book in range(1, 6)}
        batch = self.plan()
        self.complete(batch)
        batch.items[4]["archive"] = "incomplete"
        for book in range(1, 5):
            batch.checkpoint(book)
        files[2].write_bytes(b"edit")
        with self.db:
            self.db.execute("UPDATE books SET uuid='replacement' WHERE id=3")
        retry = self.plan()
        self.assertEqual([i for i, row in retry.items.items() if row["check_archive"]], [2, 3, 4, 5])
        self.assertEqual(retry.items[1]["checked_pages"], 0)
        self.assertEqual(retry.items[1]["vector"], "unavailable")
        self.complete(retry)
        self.assertEqual(retry.finish(lambda: None)["ok"], 5)
        with sqlite3.connect(batch.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM intake_archives").fetchone()[0], 0)
        db.close()
        self.assertEqual(self.plan().items, {})

    def test_interrupted_publish_keeps_archive_proof_and_fills_only_missing_thumbnail(self):
        from cps import cli_param, content_thumbs
        with patch.object(cli_param, "gd_path", str(self.root / "drive.db"), create=True):
            from cps.tasks import thumbnail
        source = self.add(1)
        cover = self.root / "cover.jpg"
        Image.new("RGB", (40, 60), "blue").save(cover)
        with ZipFile(source, "w") as archive:
            archive.write(cover, "1.jpg")
            archive.write(cover, "2.jpg")
        cfg = SimpleNamespace(config_calibre_dir=str(self.root), config_content_thumbs_enabled=True)
        with (patch.object(fs.FileSystem, "_cache_dir", str(self.root / "cache")),
              patch.object(thumbnail, "config", cfg)):
            task = thumbnail.TaskGenerateContentThumbnails()
            book, = task._books_from_archive_rows([(1, ".", "1", "CBZ")])
            batch = self.plan()
            task.intake, task.intake_checkpoint = batch.items, batch.checkpoint
            self.assertEqual(task.create_book_content_thumbnails(book), (2, 0, 0))
            calls = iter((True, False))

            def guard():
                if not next(calls):
                    raise MaintenanceError("changed")

            with self.assertRaises(MaintenanceError):
                batch.finish(guard)
            folder = Path(content_thumbs.content_book_dir(task.cache, 1))
            missing = next(folder.glob("*.jpg"))
            missing.rename(missing.with_suffix(".backup"))
            retry = self.plan()
            task.intake, task.intake_checkpoint = retry.items, retry.checkpoint
            self.assertFalse(retry.items[1]["check_archive"])
            with patch.object(thumbnail, "ArchiveCheck", side_effect=AssertionError("repeat validation")):
                self.assertEqual(task.create_book_content_thumbnails(book), (1, 1, 0))

    def test_resume_new_bytes_does_not_accept_previous_tags(self):
        from scripts.intake_status import Store
        source = self.add(2)
        batch = self.plan()
        self.complete(batch)
        batch.finish(lambda: None)
        Store(batch.path, "lib").publish({2: {"tags": "done"}})
        source.write_bytes(b"edit")
        batch = self.plan()
        self.complete(batch)
        batch.items[2].update(sha256="b" * 64, reused=False)
        batch.checkpoint(2)
        retry = self.plan()
        self.assertFalse(retry.items[2]["check_archive"])
        self.complete(retry)
        retry.finish(lambda: None)
        self.assertEqual(Store(batch.path, "lib").receipts[2]["processing"]["tags"], "changed")

    def test_changed_catalog_or_source_cannot_advance_state(self):
        source = self.add(12)
        batch = self.plan()
        self.complete(batch)
        with self.assertRaises(MaintenanceError):
            batch.finish(lambda: (_ for _ in ()).throw(MaintenanceError("changed")))
        source.write_bytes(b"replaced")
        with self.assertRaises(MaintenanceError):
            batch.finish(lambda: None)
        self.assertEqual(self.plan().items[12]["kind"], "new")

    def test_deleted_and_reimported_and_incomplete(self):
        self.db.execute("DELETE FROM books WHERE id=10")
        self.add(5)
        self.assertEqual(self.plan().finish(lambda: None)["issues"], 1)
        self.db.execute("INSERT INTO books VALUES (10,'10','.',1)")
        self.db.commit()
        batch = self.plan()
        self.assertEqual(batch.items[10]["kind"], "new")
        self.assertTrue(batch.items[5]["check_archive"])

    def test_corrupt_book_waits_for_source_change(self):
        source = self.add(6)
        batch = self.plan()
        batch.items[6].update(archive="crc", thumbnails="missing", index="ok", vector="ok", cover="ok")
        self.assertEqual(batch.finish(lambda: None)["issues"], 1)
        self.assertFalse(self.plan().items)
        source.write_bytes(b"fixed")
        self.assertTrue(self.plan().items[6]["check_archive"])

    def test_transaction_rolls_back_when_last_guard_fails(self):
        self.add(7)
        batch = self.plan()
        self.complete(batch)
        calls = iter((True, False))

        def guard():
            if not next(calls):
                raise MaintenanceError("changed")

        with self.assertRaises(MaintenanceError):
            batch.finish(guard)
        self.assertEqual(self.plan().items[7]["kind"], "new")
        with closing(sqlite3.connect(batch.path)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM intake_history").fetchone())

    def test_wrong_library_and_empty_catalog_do_not_forget_books(self):
        with self.assertRaises(MaintenanceError):
            Batch(self.app, self.root, "other")
        self.db.execute("DELETE FROM books")
        self.db.commit()
        with self.assertRaises(MaintenanceError):
            self.plan()

    def test_worker_records_actual_pages_and_cover_and_never_enqueues_extra_work(self):
        from cps import cli_param
        with patch.object(cli_param, "gd_path", str(self.root / "drive.db"), create=True):
            from cps.tasks import daily_maintenance as daily, thumbnail
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        folder = Path(cache.name).resolve()
        source = self.add(1)
        cover = self.root / "cover.jpg"
        Image.new("RGB", (40, 60), "blue").save(cover)
        with ZipFile(source, "w") as archive:
            archive.write(cover, "1.jpg")
            archive.write(cover, "2.jpg")
        task = thumbnail.TaskGenerateContentThumbnails
        books = task._books_from_archive_rows([(1, ".", "1", "CBZ")])
        self.db.execute("UPDATE data SET uncompressed_size=? WHERE book=1", (source.stat().st_size,))
        self.db.execute("DELETE FROM books WHERE id=10")
        self.db.commit()
        with sqlite3.connect(self.app) as db:
            db.execute("CREATE TABLE settings(config_calibre_dir, config_calibre_uuid)")
            db.execute("INSERT INTO settings VALUES (?, 'lib')", (str(self.root),))
            db.execute("CREATE TABLE thumbnail(entity_id,resolution,filename,type,generated_at,expiration)")
        db.close()
        cfg = SimpleNamespace(config_calibre_dir=str(self.root), config_calibre_uuid="lib",
                              config_use_google_drive=False, schedule_auto_maintenance=True,
                              schedule_generate_book_covers=False, config_content_thumbs_enabled=True,
                              schedule_generate_series_covers=False, schedule_meilisearch_sync=True,
                              config_meilisearch_enabled=True, config_meilisearch_host="test")

        def search(action, approved=None, intake=None):
            if intake:
                self.assertEqual(action, "sync")
                intake[1].update(index="ok", vector="ok")
            return {"removed": 0, "uploaded": 0, "unknown": 0}, "plan"

        with (patch.object(daily.ub, "app_DB_path", self.app),
              patch.object(cli_param, "settings_path", None, create=True),
              patch.object(daily.constants, "CACHE_DIR", folder),
              patch.object(fs.FileSystem, "_cache_dir", str(folder)),
              patch.object(daily.dbm, "maintain", return_value=({"rows": 0, "books": 1}, None)),
              patch.object(daily, "maintain_cache", return_value=({"unknown": 0}, None)),
              patch.object(daily.snapshots, "prune", return_value={"removed": 0}),
              patch.object(Batch, "checkpoint", autospec=True, side_effect=Batch.checkpoint) as checkpoint,
              patch.object(daily.meili_sync, "reconcile", side_effect=search) as sync,
              patch.object(daily.catalog_changes, "record"),
              patch.object(thumbnail, "config", cfg),
              patch.object(task, "get_books_with_comic_archives", return_value=books)):
            for checked in (1, 0):
                daily.DailyMaintenance(cfg).start(None)
                report = daily.DailyMaintenance.latest
                self.assertEqual(report["errors"], [])
                self.assertEqual(report["intake"]["ok"], checked, report)
                self.assertEqual(report["pages"], checked * 2)
            self.assertEqual(sync.call_count, 4)
            self.assertEqual(checkpoint.call_count, 1)
            self.assertNotIn("intake", sync.call_args.kwargs)
