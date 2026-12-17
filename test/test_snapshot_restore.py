"""Exercise the offline restore protocol using private, disposable SQLite pairs."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from cps import book_cleanup, database_maintenance as dbm, snapshot_restore as restore


class RestoreTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.library = self.root / "library #1"
        self.library.mkdir()
        self.app, self.catalog = self.root / "app.db", self.library / "metadata.db"
        self.args = self.app, self.library, "demo"
        with closing(sqlite3.connect(self.app)) as db, db:
            db.execute("CREATE TABLE settings(config_calibre_dir,config_calibre_uuid,schedule_auto_maintenance)")
            db.execute("INSERT INTO settings VALUES (?, 'demo', 1)", (str(self.library),))
            for table in book_cleanup.BOOK_TABLES:
                db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, book_id INTEGER)")
            for table in book_cleanup.KOBO_CHILDREN:
                db.execute(f"CREATE TABLE {table}(kobo_reading_state_id INTEGER)")
            db.execute("INSERT INTO bookmark(book_id) VALUES(1),(2)")
            db.execute("CREATE TABLE thumbnail(id INTEGER PRIMARY KEY,entity_id,type)")
            db.execute("CREATE TABLE user_session(id INTEGER PRIMARY KEY)")
            db.execute("CREATE TABLE search_snapshot(id INTEGER PRIMARY KEY)")
            db.execute("CREATE TABLE remote_auth_token(id INTEGER PRIMARY KEY)")
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.executescript("""
              CREATE TABLE library_id(uuid);
              INSERT INTO library_id VALUES ('demo');
              CREATE TABLE books(id INTEGER PRIMARY KEY,uuid,path,title);
              INSERT INTO books VALUES(1,'abc','first','old'),(2,'def','second','deleted');
              CREATE TABLE data(book,name,format);
              INSERT INTO data VALUES(1,'a','CBZ'),(2,'b','CBZ');
              CREATE TRIGGER books_delete_trg AFTER DELETE ON books
              BEGIN DELETE FROM data WHERE book=OLD.id; END;
            """)
        self.live = self.library / "first" / "a.cbz"
        self.live.parent.mkdir()
        self.live.write_bytes(b"unchanged")
        self.label = dbm.backup_pair(self.app, self.catalog, "demo")
        self.params = (*self.args, self.label)
        self.sql(self.catalog, "DELETE FROM books WHERE id=2")
        self.sql(self.catalog, "UPDATE books SET title='new'")
        self.sql(self.app, "DELETE FROM bookmark")

    def sql(self, path, statement):
        with closing(sqlite3.connect(path)) as db, db:
            return db.execute(statement).fetchall()

    def assert_live(self, restored=False):
        self.assertEqual(self.sql(self.app, "SELECT book_id FROM bookmark"), [(1,)] if restored else [])
        self.assertEqual(self.sql(self.catalog, "SELECT id,title FROM books"), [(1, 'old' if restored else 'new')])
        self.assertEqual(self.live.read_bytes(), b"unchanged")

    def request(self):
        report = restore.preview(*self.params)
        self.assertTrue(report["ready"], report)
        self.assertEqual((report["books"], report["current"], report["skipped"]), (2, 1, 1))
        return restore.queue_restore(*self.params, report["fingerprint"])

    def test_recover_restores_pair_and_skips_deleted_books(self):
        self.sql(self.catalog, "PRAGMA journal_mode=WAL")
        self.sql(self.app, "PRAGMA journal_mode=WAL")
        ticket = self.request()
        self.assert_live()
        self.assertEqual(restore.last_result(self.app)["status"], "pending")
        restore.recover(self.app, ticket)
        result = restore.last_result(self.app)
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["skipped"], 1)
        self.assert_live(True)
        guard = self.root / ".calibre-web-backups" / result["backup"]
        restore.snapshots.verify_pair(self.app, "demo", result["backup"])
        self.assertEqual({p.name for p in guard.iterdir()}, {"app.db", "metadata.db", "snapshot.json"})
        self.assertEqual(self.sql(guard / "app.db", "SELECT * FROM bookmark"), [])
        self.assertEqual(self.sql(guard / "metadata.db", "SELECT title FROM books"), [("new",)])
        restore.recover(self.app, ticket)
        self.assertEqual(restore.last_result(self.app), result)

    def test_restore_cannot_reinstate_revoked_credentials(self):
        tables = ("access_device", "access_pin", "passkey_challenge", "passkey", "passkey_pause", "device_login")
        for table in tables:
            self.sql(self.app, f"CREATE TABLE {table}(user_id INTEGER)")
            self.sql(self.app, f"INSERT INTO {table} VALUES(1)")
        label = dbm.backup_pair(self.app, self.catalog, "demo")
        for table in tables:
            self.sql(self.app, f"DELETE FROM {table}")
        report = restore.preview(*self.args, label)
        restore.recover(self.app, restore.queue_restore(*self.args, label, report["fingerprint"]))
        self.assertEqual(restore.last_result(self.app)["status"], "success")
        for table in tables:
            self.assertEqual(self.sql(self.app, f"SELECT * FROM {table}"), [], table)

    def test_renamed_archive(self):
        self.live = self.live.rename(self.live.with_name("renamed.cbz"))
        self.sql(self.catalog, "UPDATE data SET name='renamed'")
        restore.recover(self.app, self.request())
        self.assert_live(True)
        self.assertEqual(self.sql(self.catalog, "SELECT name FROM data"), [("renamed",)])

    def test_renamed_directory_uses_saved_sort_rule(self):
        self.sql(self.app, "ALTER TABLE settings ADD COLUMN config_title_regex TEXT DEFAULT '^(The) '")
        self.sql(self.catalog, "ALTER TABLE books ADD COLUMN sort TEXT")
        self.sql(self.catalog, "UPDATE books SET title='The Archive'")
        self.sql(self.catalog, """CREATE TRIGGER path_update AFTER UPDATE OF path ON books
                 BEGIN UPDATE books SET sort=title_sort(NEW.title) WHERE id=NEW.id; END""")
        label = dbm.backup_pair(self.app, self.catalog, "demo")
        self.live.parent.rename(self.library / "renamed")
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.create_function("title_sort", 1, str)
            db.execute("UPDATE books SET path='renamed'")
        args = (*self.args, label)
        ticket = restore.queue_restore(*args, restore.preview(*args)["fingerprint"])
        restore.recover(self.app, ticket)
        self.assertEqual(restore.last_result(self.app)["status"], "success")
        self.assertEqual(self.sql(self.catalog, "SELECT path,sort FROM books"), [("renamed", "Archive, The")])

    def test_unsafe_previews(self):
        self.sql(self.catalog, "INSERT INTO books VALUES(4,'added','elsewhere','other')")
        self.assertEqual(restore.preview(*self.params)["reason"], "added")
        self.sql(self.catalog, "DELETE FROM books WHERE id=4")
        self.sql(self.catalog, "UPDATE books SET uuid='reused'")
        self.assertEqual(restore.preview(*self.params)["reason"], "conflict")
        self.sql(self.catalog, "UPDATE books SET uuid='abc'")
        self.live.rename(self.live.with_suffix(".missing"))
        self.assertEqual(restore.preview(*self.params)["reason"], "files")
        restore.recover(self.root / "not-installed.db")
        self.assertIsNone(restore.last_result(self.app))

    def test_rejects_changed_requests_and_missing_ticket(self):
        fingerprint = restore.preview(*self.params)["fingerprint"]
        self.sql(self.app, "INSERT INTO bookmark(book_id) VALUES(1)")
        with self.assertRaises(dbm.MaintenanceError):
            restore.queue_restore(*self.params, fingerprint)
        self.sql(self.app, "DELETE FROM bookmark")
        self.request()
        restore.recover(self.app)
        self.assertEqual(restore.last_result(self.app)["status"], "error")
        self.assert_live()
        ticket = self.request()
        self.sql(self.catalog, "UPDATE books SET title='later'")
        restore.recover(self.app, ticket)
        self.assertEqual(restore.last_result(self.app)["error"], "changed")
        self.assertEqual(self.sql(self.catalog, "SELECT title FROM books"), [("later",)])

    def test_refuses_mismatched_saved_library(self):
        moved = self.library.rename(self.root / "elsewhere")
        with closing(sqlite3.connect(self.app)) as db, db:
            db.execute("UPDATE settings SET config_calibre_dir=?", (str(moved),))
        report = restore.preview(self.app, moved, "demo", self.label)
        self.assertFalse(report["ready"])
        self.assertEqual(report["reason"], "incompatible")

    def test_rechecks_snapshot_between_inspection_and_staging(self):
        ticket = self.request()
        original = restore._stage

        def changed(*args, **kwargs):
            folder = restore.snapshots.snapshot_folder(self.app, self.label)
            self.sql(folder / "metadata.db", "UPDATE books SET title='different'")
            return original(*args, **kwargs)

        with patch.object(restore, "_stage", side_effect=changed):
            restore.recover(self.app, ticket)
        self.assertEqual(restore.last_result(self.app).get("error"), "changed")
        self.assert_live()

    def test_locked_library_never_modifies_first_database(self):
        ticket = self.request()
        with closing(sqlite3.connect(self.catalog)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            restore.recover(self.app, ticket)
        self.assertEqual(restore.last_result(self.app)["status"], "error")
        self.assert_live()

    def test_second_write_failure_rolls_back(self):
        ticket = self.request()
        original = restore._publish
        def fail_once(source, target):
            if target.execute("PRAGMA database_list").fetchone()[2] == str(self.catalog):
                raise OSError("disk error")
            original(source, target)
        with patch.object(restore, "_publish", side_effect=fail_once):
            restore.recover(self.app, ticket)
        self.assert_live()
        self.assertEqual(restore.last_result(self.app)["status"], "error")

    def test_process_exit_mid_swap_rolls_back_on_next_start(self):
        self.sql(self.catalog, "PRAGMA journal_mode=WAL")
        self.sql(self.app, "PRAGMA journal_mode=WAL")
        ticket = self.request()
        original = restore._publish
        def simulate_exit(source, target):
            original(source, target)
            raise SystemExit()
        with patch.object(restore, "_publish", side_effect=simulate_exit), self.assertRaises(SystemExit):
            restore.recover(self.app, ticket)
        self.assertEqual(self.sql(self.app, "SELECT book_id FROM bookmark"), [(1,)])
        restore.recover(self.app)
        self.assertEqual(restore.last_result(self.app)["error"], "interrupted")
        self.assert_live()
