"""Snapshot boundaries and retention with disposable creator databases."""
import json
import sqlite3
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

import test_snapshot_restore as restore
import test_snapshots as retention
from cps import creator_backup, database_maintenance as dbm, snapshots
from scripts.extract_snapshot import extract


class CreatorBackupTest(TestCase):
    sql = restore.RestoreTest.sql

    def setUp(self):
        restore.RestoreTest.setUp(self)
        self.edits = self.root / "creators.edits.db"
        self.sql(self.edits, "CREATE TABLE edits(key, face)")
        self.sql(self.edits, "INSERT INTO edits VALUES ('test', x'010203')")

    def daily(self):
        return dbm.maintain(*self.args, "daily")[0]

    def test_directory_upgrade_creates_snapshot_but_fallback_cannot_replace_it(self):
        old, current = (self.root / name for name in ("creators.db", "creators.v2.db"))
        self.sql(old, "CREATE TABLE directory(key)")
        self.daily()
        self.sql(current, "CREATE TABLE directory(key, value)")
        with patch.object(creator_backup.sys, "platform", "linux"):
            label = self.daily()["backup"]
            self.assertNotIn("backup", self.daily())
        files = snapshots.verify_pair(self.app, "demo", label)["creator_files"]
        self.assertEqual(files, [self.edits.name, current.name])
        current.rename(self.root / "disconnected.db")
        with self.assertRaisesRegex(dbm.MaintenanceError, "creator_mismatch"):
            self.daily()

    def test_manual_only_change_and_derived_cache_reuse(self):
        art = self.root / "creators.banners.db"
        art.write_bytes(b"ignored")
        first = self.daily()["backup"]
        self.assertEqual(snapshots.verify_pair(self.app, "demo", first)["creator_files"], [self.edits.name])
        art.write_bytes(b"changed")
        self.assertEqual(self.daily()["backup_status"], "verified_unchanged")
        self.sql(self.edits, "UPDATE edits SET face=x'030201'")
        second = self.daily()["backup"]
        self.assertNotEqual(first, second)
        self.assertNotIn("backup", self.daily())
        rows = {r["id"]: r for r in snapshots.list_snapshots(self.app, "demo")}
        self.assertFalse(rows[self.label]["creator_match"])
        self.assertTrue(rows[second]["creator_match"])
        self.assertEqual(rows[second]["creator_bytes"], self.edits.stat().st_size)

    def test_wal_commits_and_extraction_without_originals(self):
        with closing(sqlite3.connect(self.edits)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO edits VALUES ('new', x'ff')")
            db.commit()
            self.assertTrue(self.edits.with_suffix(".db-wal").stat().st_size)
            label = self.daily()["backup"]
            self.assertNotIn("backup", self.daily())
        self.edits.rename(self.root / "disconnected.db")
        with self.assertRaisesRegex(dbm.MaintenanceError, "creator_mismatch"):
            self.daily()
        target = self.root / "offline"
        files = extract(self.root / "absent.db", "demo", label, target)
        self.assertIn(self.edits.name, files)
        self.assertEqual(self.sql(target / self.edits.name, "SELECT count(*) FROM edits"), [(2,)])
        with self.assertRaises(FileExistsError):
            extract(self.app, "demo", label, target)

    def test_modified_snapshot_and_invalid_manifest_are_never_trusted(self):
        label = self.daily()["backup"]
        folder = snapshots.snapshot_folder(self.app, label)
        self.sql(folder / self.edits.name, "UPDATE edits SET face=x'020301'")
        with self.assertRaisesRegex(dbm.MaintenanceError, "integrity"):
            snapshots.verify_pair(self.app, "demo", label)
        manifest = folder / "snapshot.json"
        contents = json.loads(manifest.read_text())
        for field in ("files", "hashes"):
            contents[field]["../outside.db"] = contents[field].pop(self.edits.name)
        manifest.write_text(json.dumps(contents))
        self.assertFalse(snapshots.list_snapshots(self.app, "demo")[0]["valid"])
        self.assertTrue(self.daily()["backup_previous_invalid"])

    def test_change_during_backup_never_publishes(self):
        original = creator_backup.save

        def concurrent(app, folder):
            result = original(app, folder)
            self.sql(self.edits, "UPDATE edits SET face=x'00'")
            return result

        with patch.object(creator_backup, "save", concurrent), self.assertRaisesRegex(dbm.MaintenanceError, "changed"):
            self.daily()
        self.assertEqual(snapshots.latest_folder(self.app).name, self.label)

    def test_symlink_cannot_substitute_a_creator_database(self):
        (self.root / "creators.discovery.db").symlink_to(self.edits)
        with self.assertRaises(dbm.MaintenanceError):
            self.daily()


class CreatorRetentionTest(TestCase):
    create = retention.SnapshotsTest.create

    def test_retention_and_pin_keep_whole_generations(self):
        retention.SnapshotsTest.setUp(self)
        with closing(sqlite3.connect(self.root / "creators.edits.db")) as db:
            db.execute("CREATE TABLE creator_merges(alias,canonical)")
        old = [self.create(500 + i) for i in range(7)]
        snapshots.set_pin(self.app, self.library, old[-1], True)
        self.assertEqual(snapshots.prune(self.app, self.library)["removed"], 1)
        self.assertFalse((self.backups / old[-2]).exists())
        pinned = snapshots.verify_pair(self.app, self.library, old[-1])
        self.assertTrue(pinned["pinned"])
        self.assertEqual(pinned["creator_files"], ["creators.edits.db"])
