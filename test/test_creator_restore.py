"""Offline restore with manual creator changes and synthetic library data."""
import json
import os
import shutil
import sqlite3
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

import test_snapshot_restore as fixture
from cps import creator_directory, database_maintenance as dbm, snapshot_restore as restore


class CreatorRestoreTest(TestCase):
    sql = fixture.RestoreTest.sql

    def setUp(self):
        fixture.RestoreTest.setUp(self)
        self.legacy = self.params
        self.primary = self.root / "creators.v2.db"
        self.edits = self.root / "creators.edits.db"
        self.discovery = self.root / "creators.discovery.db"
        with closing(sqlite3.connect(self.primary)) as db, db:
            db.execute("PRAGMA user_version=1")
            db.execute("CREATE TABLE directory(key TEXT PRIMARY KEY, value TEXT)")
            db.executemany("INSERT INTO directory VALUES(?,?)", [
                ("original", '{"1":"a1","2":"a2"}'), ("profiles", "{}"), ("books", "{}")])
            db.execute("CREATE TABLE photos(hash TEXT PRIMARY KEY, mime TEXT, image BLOB)")
            db.execute("INSERT INTO photos VALUES('one','image/png',x'0012')")
        self.sql(self.discovery, "CREATE TABLE ignored_pairs(left_key TEXT, right_key TEXT)")
        self.sql(self.discovery, "INSERT INTO ignored_pairs VALUES('a1','a3')")
        location = patch.object(creator_directory, "location", return_value=self.primary)
        location.start()
        self.addCleanup(location.stop)
        token = creator_directory.save_edit("a1", "", dict(face=b"old", decision="accepted"))
        self.token = creator_directory.save_edit("a1", token, dict(
            aliases=json.dumps(["alias"]), face=b"manual", decision="uploaded", banner=b"banner",
            background=b"custom", links=json.dumps(["https://example.org"])))
        self.sql(self.edits, "CREATE TABLE creator_merges(alias TEXT PRIMARY KEY, canonical TEXT, "
                             "operation TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)")
        self.sql(self.edits, "INSERT INTO creator_merges(alias,canonical,operation) VALUES('a2','a1','merge')")
        self.sql(self.edits, "PRAGMA journal_mode=WAL")
        self.saved = self.contents()
        label = dbm.backup_pair(self.app, self.catalog, "demo")
        self.params = (*self.args, label)
        self.sql(self.primary, "UPDATE photos SET image=x'2222'")
        self.sql(self.edits, "DELETE FROM creator_merges")
        creator_directory.save_edit("a1", self.token, dict(decision="hidden", face=b""))
        self.sql(self.discovery, "DELETE FROM ignored_pairs")
        self.sql(self.app, "INSERT INTO bookmark(book_id) VALUES(1)")
        self.sql(self.catalog, "UPDATE books SET title='later'")
        self.current = self.contents()

    def contents(self):
        rows = []
        for path in (self.primary, self.discovery, self.edits):
            with closing(sqlite3.connect(path)) as db:
                rows.append(list(db.iterdump()))
        return rows

    def request(self):
        report = restore.preview(*self.params)
        self.assertEqual(report["creator_count"], 3)
        self.assertNotIn("alias", json.dumps(report))
        return restore.queue_restore(*self.params, report["fingerprint"])

    def test_restores_all_editorial_history_and_undo(self):
        restore.recover(self.app, self.request())
        self.assertEqual(restore.last_result(self.app)["status"], "success")
        self.assertEqual(self.contents(), self.saved)
        self.assertEqual(self.sql(self.app, "SELECT book_id FROM bookmark"), [])
        creator_directory.save_edit("a1", self.token, {}, undo=True)
        self.assertEqual(self.sql(self.edits, "SELECT face FROM edits"), [(b"old",)])

    def test_declines_legacy_pair_or_changed_inventory(self):
        self.assertEqual(restore.preview(*self.legacy)["reason"], "creator_mismatch")
        ticket = self.request()
        self.edits.rename(self.root / "unavailable.db")
        self.assertEqual(restore.preview(*self.params)["reason"], "creator_mismatch")
        restore.recover(self.app, ticket)
        self.assertEqual(restore.last_result(self.app)["error"], "creator_mismatch")
        self.assertFalse(self.edits.exists())
        self.assertEqual(self.sql(self.app, "SELECT book_id FROM bookmark"), [(1,)])

    def test_rejects_edit_after_approval(self):
        ticket = self.request()
        self.sql(self.edits, "UPDATE edits SET face=x'1234'")
        restore.recover(self.app, ticket)
        self.assertEqual(restore.last_result(self.app)["error"], "changed")
        self.assertEqual(self.sql(self.edits, "SELECT face FROM edits"), [(b"\x12\x34",)])

    def test_changed_creator_location_invalidates_ticket_even_if_contents_match(self):
        ticket = self.request()
        elsewhere = self.root / "other"
        elsewhere.mkdir()
        for path in (self.primary, self.edits, self.discovery):
            shutil.copyfile(path, elsewhere / path.name)
        with patch.dict(os.environ, CALIBRE_WEB_CREATORS=str(elsewhere / self.primary.name)):
            restore.recover(self.app, ticket)
        self.assertEqual(restore.last_result(self.app)["error"], "changed")
        self.assert_rolled_back()

    def interrupt(self, error):
        original = restore._publish

        def fail_last(source, target):
            if source.name == self.primary.name:
                raise error
            original(source, target)

        with patch.object(restore, "_publish", side_effect=fail_last):
            restore.recover(self.app, self.request())

    def assert_rolled_back(self):
        self.assertEqual(self.contents(), self.current)
        self.assertEqual(self.sql(self.app, "SELECT book_id FROM bookmark"), [(1,)])
        self.assertEqual(self.sql(self.catalog, "SELECT title FROM books"), [("later",)])

    def test_write_failure_rolls_back_every_database(self):
        self.interrupt(OSError("disk error"))
        self.assertEqual(restore.last_result(self.app)["error"], "rollback")
        self.assert_rolled_back()

    def test_crash_requires_same_inventory_on_next_boot(self):
        with self.assertRaises(SystemExit):
            self.interrupt(SystemExit())
        self.assertEqual(self.sql(self.edits, "SELECT alias FROM creator_merges"), [("a2",)])
        missing = self.edits.rename(self.root / "unavailable.db")
        with self.assertRaises(dbm.MaintenanceError):
            restore.recover(self.app)
        self.assertFalse(self.edits.exists())
        missing.rename(self.edits)
        restore.recover(self.app)
        self.assertEqual(restore.last_result(self.app)["error"], "interrupted")
        self.assert_rolled_back()
