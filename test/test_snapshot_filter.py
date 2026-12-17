"""Exercise pair filtering on disposable staging databases."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase


class FilterTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = Path(temp.name) / "app.db"
        self.catalog = Path(temp.name) / "metadata.db"
        with closing(sqlite3.connect(self.catalog)) as db:
            db.executescript("""
                CREATE TABLE books(id INTEGER PRIMARY KEY);
                INSERT INTO books VALUES(1),(2);
                CREATE TABLE data(book);
                INSERT INTO data VALUES(1),(2);
                CREATE TABLE custom_column_1(book);
                INSERT INTO custom_column_1 VALUES(1),(2);
                CREATE TABLE _audit_log(book);
                INSERT INTO _audit_log VALUES(2);
                CREATE TRIGGER books_delete AFTER DELETE ON books BEGIN
                  DELETE FROM data WHERE book=OLD.id;
                END;
            """)
        with closing(sqlite3.connect(self.app)) as db:
            db.executescript("""
                CREATE TABLE settings(id);
                INSERT INTO settings VALUES(1);
                CREATE TABLE personal_shelf(book_id);
                INSERT INTO personal_shelf VALUES(1),(2),(3);
                CREATE TABLE kobo_reading_state(id,book_id);
                INSERT INTO kobo_reading_state VALUES(5,2);
                CREATE TABLE kobo_statistics(kobo_reading_state_id);
                INSERT INTO kobo_statistics VALUES(5);
                CREATE TABLE thumbnail(entity_id,type);
                INSERT INTO thumbnail VALUES(2,1),(2,2);
                CREATE TABLE user_session(id);
                INSERT INTO user_session VALUES(1);
            """)

    def test_filter_only_missing_books_and_keep_audit_and_series(self):
        from cps.snapshot_filter import filter_deleted
        filter_deleted(self.app, self.catalog, {2}, auto_maintenance=True)
        with closing(sqlite3.connect(self.catalog)) as db:
            for table in ("books", "data", "custom_column_1"):
                self.assertEqual(db.execute("SELECT * FROM " + table).fetchall(), [(1,)])
            self.assertEqual(db.execute("SELECT book FROM _audit_log").fetchall(), [(2,)])
        with closing(sqlite3.connect(self.app)) as db:
            self.assertEqual(db.execute("SELECT * FROM personal_shelf").fetchall(), [(1,)])
            self.assertEqual(db.execute("SELECT * FROM thumbnail").fetchall(), [(2, 2)])
            for table in ("kobo_reading_state", "kobo_statistics", "user_session"):
                self.assertFalse(db.execute("SELECT * FROM " + table).fetchall())
            self.assertEqual(db.execute("SELECT schedule_auto_maintenance FROM settings").fetchone(), (1,))

    def test_restore_forgets_devices_but_keeps_profile_images(self):
        from cps.snapshot_filter import filter_deleted
        with closing(sqlite3.connect(self.app)) as db:
            db.executescript("""
                CREATE TABLE device_login(user_id);
                INSERT INTO device_login VALUES(1);
                CREATE TABLE profile_avatar(user_id);
                INSERT INTO profile_avatar VALUES(1);
            """)
        filter_deleted(self.app, self.catalog, set())
        with closing(sqlite3.connect(self.app)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM device_login").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM profile_avatar").fetchone(), (1,))

    def test_refuse_empty_result(self):
        from cps.snapshot_filter import filter_deleted
        from cps.database_maintenance import MaintenanceError
        with self.assertRaises(MaintenanceError):
            filter_deleted(self.app, self.catalog, {1, 2})
        with closing(sqlite3.connect(self.catalog)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM books").fetchone(), (2,))
