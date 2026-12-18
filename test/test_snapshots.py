"""Retention and evidence checks on tiny, isolated SQLite pairs."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from cps import database_maintenance as dbm, library_history, meili_sync


class SnapshotsTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.app = self.root / "app.db"
        self.catalog = self.root / "metadata.db"
        self.library = "test"
        self.backups = self.root / ".calibre-web-backups"
        with closing(sqlite3.connect(self.app)) as db, db:
            db.execute("CREATE TABLE settings(config_calibre_dir,config_calibre_uuid)")
            db.execute("INSERT INTO settings VALUES (?,?)", (str(self.root), self.library))
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.executescript("""
                CREATE TABLE library_id(uuid);
                INSERT INTO library_id VALUES ('test');
                CREATE TABLE books(id INTEGER PRIMARY KEY, title);
                INSERT INTO books VALUES (1,'first');
                CREATE TABLE comments(book, text);
            """)
            for table, key in (("authors", "author"), ("tags", "tag"), ("publishers", "publisher"),
                               ("series", "series")):
                db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, name)")
                db.execute(f"CREATE TABLE books_{table}_link(book, {key})")

    def create(self, days=0, kind="daily"):
        now = datetime.now(timezone.utc) - timedelta(days=days)
        with patch.object(dbm, "datetime") as clock:
            clock.now.return_value = now
            return dbm.backup_pair(self.app, self.catalog, self.library, kind)

    def test_new_pair_tags_verifies_and_detects_same_size_edits(self):
        result, _ = dbm.maintain(self.app, self.root, self.library, "backup")
        path = self.backups / result["backup"]
        self.assertTrue((path / "snapshot.json").is_file())
        from cps import snapshots as s
        args = self.app, self.library, result["backup"]
        self.assertEqual(s.snapshot_folder(self.app, result["backup"]), path)
        report = s.verify_pair(*args)
        self.assertEqual((report["books"], report["kind"]), (1, "manual"))
        self.assertEqual(set(report["hashes"]), {"app.db", "metadata.db"})
        with self.assertRaises(dbm.MaintenanceError):
            s.verify_pair(self.app, "foreign", result["backup"])
        with closing(sqlite3.connect(path / "metadata.db")) as db, db:
            db.execute("UPDATE books SET title='other'")
        with self.assertRaises(dbm.MaintenanceError):
            s.verify_pair(*args)
        with self.assertRaises(dbm.MaintenanceError):
            s.set_pin(*args, True)

    def test_retained_floor_and_non_daily_grace(self):
        from cps import snapshots as s
        old = [self.create(500+i) for i in range(6)]
        self.assertEqual(s.prune(self.app, self.library)["removed"], 1)
        self.assertFalse((self.backups / old[-1]).exists())
        self.assertTrue(all((self.backups / i).exists() for i in old[:5]))
        for kind in ("restore", "manual", "cleanup"):
            self.create(18, kind)
        self.create(18)
        self.create(18)
        self.create(18)
        self.create(18)
        rows = s.list_snapshots(self.app, self.library)
        self.assertFalse(any(row["expires"] for row in rows if row["kind"] != "daily"))

    def test_verified_pinned_extra_files_and_untrusted_folders(self):
        from cps import snapshots as s
        pinned, extras, tampered, legacy, bad = (self.create(500+i) for i in range(5))
        (self.backups / legacy / "snapshot.json").unlink()
        (self.backups / extras / "additional").mkdir()
        (self.backups / bad / "snapshot.json").write_text("{}")
        (self.backups / tampered / "metadata.db").write_bytes(b"damaged")
        for n in range(6):
            self.create(n)
        s.set_pin(self.app, self.library, pinned, True)
        rows = {row["id"]: row for row in s.list_snapshots(self.app, self.library)}
        self.assertTrue(rows[pinned]["pinned"])
        self.assertTrue(rows[extras]["protected"])
        self.assertEqual(rows[legacy]["kind"], "legacy")
        self.assertFalse(rows[bad]["expires"])
        s.prune(self.app, self.library)
        for name in (pinned, extras, tampered, bad):
            self.assertTrue((self.backups / name).is_dir())
        s.set_pin(self.app, self.library, pinned, False)
        self.assertEqual(s.prune(self.app, self.library)["removed"], 1)
        self.assertFalse((self.backups / pinned).exists())
        self.assertEqual(s.prune(self.app, self.library)["removed"], 0)

    def test_preserve_history_even_for_changed_titles(self):
        from cps import snapshots as s
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("INSERT INTO books VALUES (9,'old')")
        for n in range(2):
            self.create(500+n)
            with closing(sqlite3.connect(self.catalog)) as db, db:
                db.execute("UPDATE books SET title='new' WHERE id=9")
        with closing(sqlite3.connect(self.catalog)) as db, db:
            # This historical fixture predates the language tables.
            original = meili_sync._documents(db, "main", legacy=True)[9]
            db.execute("DELETE FROM books WHERE id=9")
        for n in range(5):
            self.create(n)
        self.assertEqual(s.prune(self.app, self.library)["removed"], 2)
        self.assertIn(9, library_history.known_ids(self.app, self.library))
        for title in ("old", "new"):
            digest = meili_sync._document_digest(dict(original, title=title))
            self.assertEqual(meili_sync._ownership(self.app, self.library, ("idx",), {}, {9: digest}),
                             ({9}, False))
        with self.assertRaises(dbm.MaintenanceError):
            meili_sync._ownership(self.app, self.library, ("idx",), {}, {9: "unknown"})

    def test_reject_paths_and_links(self):
        from cps import snapshots as s
        name = self.create()
        target = self.backups / name
        link = "20010101T000000Z-0102030405"
        (self.backups / link).symlink_to(target, target_is_directory=True)
        for label in (link, "../" + name, name + ".incomplete", None, str(target)):
            with self.assertRaises(dbm.MaintenanceError):
                s.snapshot_folder(self.app, label)
        (target / "app.db").unlink()
        (target / "app.db").symlink_to(self.app)
        with self.assertRaises(dbm.MaintenanceError):
            s.verify_pair(self.app, self.library, name)

    def test_newest_label_ignores_pin_but_not_broken_manifest(self):
        from cps import snapshots as s
        old = self.create(1)
        new = self.create()
        s.set_pin(self.app, self.library, old, True)
        self.assertEqual(s.latest_folder(self.app).name, new)
        with closing(sqlite3.connect(self.app)) as connection:
            connection.execute("ATTACH DATABASE ? AS catalog", (str(self.catalog),))
            self.assertTrue(dbm._already_saved(connection, self.app))
            (self.backups / new / "snapshot.json").write_text("{}")
            self.assertFalse(dbm._already_saved(connection, self.app))

    def test_corrupt_snapshot_is_not_history_evidence(self):
        name = self.create()
        (self.backups / name / "metadata.db").write_bytes(b"damaged" * 150)
        self.assertFalse(library_history.known_ids(self.app, self.library))

    def test_retire_requires_successful_evidence_and_unchanged_pair(self):
        from cps import snapshots as s
        old = self.backups / self.create(500)
        for n in range(5):
            self.create(n)
        with patch.object(library_history, "remember_catalog", side_effect=OSError("full")), self.assertRaises(OSError):
            s.prune(self.app, self.library)
        self.assertTrue((old / "metadata.db").is_file())

        def changed(*_):
            (old / "other").write_bytes(b"do not remove")

        with patch.object(library_history, "remember_catalog", side_effect=changed), \
                self.assertRaises(dbm.MaintenanceError):
            s.prune(self.app, self.library)
        self.assertEqual((old / "other").read_bytes(), b"do not remove")
        self.assertTrue(s.verify_pair(self.app, self.library, old.name)["protected"])

    def test_local_calendar_union_of_buckets(self):
        from cps import snapshots as s
        now = datetime(2026, 11, 28, 12).astimezone()
        ages = [0, 1, 2, 3, 4, 5, 12, 13, 14, 15, 18, 25, 36, 40, 44, 47, 54, 55, 65, 83, 150, 340, 370]
        rows = []
        for n in ages:
            label = (now - timedelta(days=n)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ-0123456789")
            rows.append(dict(id=label, kind="daily", valid=True, protected=False, pinned=False))
        s._retention(rows, now)
        self.assertEqual([n for n, row in zip(ages, rows) if row["expires"]], [14, 15, 18, 40, 47, 55, 83, 370])

    def test_legacy_sqlite_sidecars_never_pruned(self):
        from cps import snapshots as s
        old = self.backups / self.create(500)
        (old / "snapshot.json").unlink()
        (old / "app.db-shm").write_bytes(b"sidecar")
        (old / "app.db-wal").touch()
        for n in range(5):
            self.create(n)
        self.assertTrue(s.verify_pair(self.app, self.library, old.name)["protected"])
        self.assertEqual(s.prune(self.app, self.library)["removed"], 0)
        self.assertFalse((old / "snapshot.json").exists())
        (old / "app.db-wal").write_bytes(b"not empty")
        with self.assertRaises(dbm.MaintenanceError):
            s.verify_pair(self.app, self.library, old.name)

    def test_unknown_manifest_and_pending_restore_block_retirement(self):
        from cps import snapshots as s, snapshot_restore
        ready = self.backups / self.create(500)
        unknown = self.backups / self.create(501) / "snapshot.json"
        unknown.write_text(json.dumps(dict(json.loads(unknown.read_text()), unexpected="other")))
        for n in range(5):
            self.create(n)
        with patch.object(snapshot_restore, "last_result", return_value={"status": "pending"}):
            self.assertEqual(s.prune(self.app, self.library)["removed"], 0)
        self.assertEqual(s.prune(self.app, self.library)["removed"], 1)
        self.assertTrue(unknown.exists())
        self.assertFalse(ready.exists())

    def test_edited_archive_never_authorizes_cleanup(self):
        from cps import snapshots as s
        name = self.create()
        with closing(sqlite3.connect(self.backups / name / "metadata.db")) as catalog, catalog:
            catalog.execute("INSERT INTO books VALUES (99, 'added')")
        self.assertNotIn(99, library_history.known_ids(self.app, self.library))
        self.assertEqual(s.prune(self.app, self.library)["removed"], 0)
        with self.assertRaises(dbm.MaintenanceError):
            s.verify_pair(self.app, self.library, name)

    def test_unrestorable_empty_copies_never_displace_the_five_latest_good_pairs(self):
        from cps import snapshots as s
        for n in range(5):
            self.create(500+n)
        with closing(sqlite3.connect(self.catalog)) as catalog, catalog:
            catalog.execute("DELETE FROM books")
        self.create()
        self.assertEqual(s.prune(self.app, self.library)["removed"], 0)
        rows = s.list_snapshots(self.app, self.library)
        self.assertTrue(rows[0]["protected"])
        self.assertFalse(any(row["expires"] for row in rows))
