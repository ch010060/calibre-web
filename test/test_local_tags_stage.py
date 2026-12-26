"""The offline importer must never rewrite manual labels, reviews or unrelated app data."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import local_tags_stage as stage


class LocalTagStageTest(unittest.TestCase):
    def setUp(self):
        files = TemporaryDirectory()
        self.addCleanup(files.cleanup)
        folder = Path(files.name)
        self.app = folder / "app.db"
        self.lib = folder / "metadata.db"
        self.plan = folder / "plan.jsonl"
        self.before = folder / "before"
        self.revert = folder / "revert"
        self.cbz = folder / "test.cbz"
        self.cbz.write_bytes(b"fixture")
        with closing(sqlite3.connect(self.app)) as con:
            con.executescript("""
                CREATE TABLE ai_tag(book_id,book_uuid,tag_id,tag_name,tag_key,state,version,promoted_by,
                    PRIMARY KEY(book_id,book_uuid,tag_id), UNIQUE(book_id,book_uuid,tag_key));
                INSERT INTO ai_tag VALUES(8,'unrelated',3,'Green','green','accepted','untouched',NULL);
            """)
        with closing(sqlite3.connect(self.lib)) as con:
            con.executescript("""
                CREATE TABLE books(id,uuid,path);
                CREATE TABLE data(book,format,name);
                CREATE TABLE tags(id,name);
                CREATE TABLE books_tags_link(book,tag);
                INSERT INTO books VALUES(1,'abc','');
                INSERT INTO data VALUES(1,'CBZ','test');
                INSERT INTO tags VALUES(1,'Blue'),(2,'角色:Blue'),(3,'Green'),(4,' ＢＬＵＥ ');
                INSERT INTO books_tags_link VALUES(1,4);
            """)
        self.item = dict(book_id=1, book_uuid="abc", mt=self.cbz.stat().st_mtime_ns, size=7,
                         manual=[" ＢＬＵＥ "],
                         tags=[dict(tag_id=1, tag_name="Blue", state="accepted"),
                               dict(tag_id=2, tag_name="角色:Blue", state="pending"),
                               dict(tag_id=3, tag_name="Green", state="accepted")])
        self.original = self.app.read_bytes()
        self.metadata = self.lib.read_bytes()

    def stage(self, apply=None):
        self.plan.write_text(json.dumps(self.item) + "\n", encoding="utf-8")
        return stage.stage_batch(self.app, self.lib, plan=self.plan, apply=apply)

    def test_preview_backup_replay_and_scoped_undo(self):
        self.assertEqual(self.stage(), dict(books=1, candidates=3, manual=1, existing=0, changes=2,
                                            preserved=0, applied=False))
        self.assertEqual(self.app.read_bytes(), self.original)
        self.assertTrue(self.stage(self.before)["applied"])
        with closing(sqlite3.connect(self.before / "app.db")) as con:
            self.assertEqual(con.execute("SELECT version FROM ai_tag").fetchall(), [("untouched",)])
        with closing(sqlite3.connect(self.app)) as con, con:
            con.execute("UPDATE ai_tag SET state='promoted', promoted_by=2, version='review' WHERE tag_id=2")
        self.assertEqual(self.stage(self.before)["existing"], 2)
        self.assertEqual(stage.stage_batch(self.app, self.lib, undo=self.before)["changes"], 1)
        result = stage.stage_batch(self.app, self.lib, undo=self.before, apply=self.revert)
        self.assertEqual((result["changes"], result["preserved"]), (1, 1))
        self.assertEqual(stage.stage_batch(self.app, self.lib, undo=self.before)["changes"], 0)
        with closing(sqlite3.connect(self.app)) as con:
            self.assertEqual(con.execute("SELECT version FROM ai_tag ORDER BY book_id").fetchall(),
                             [("review",), ("untouched",)])
        self.assertEqual(self.metadata, self.lib.read_bytes())

    def test_bad_identity_or_archive_refuses_whole_batch(self):
        for field, bad in (("book_uuid", "new"), ("mt", 1), ("size", 1), ("book_id", True),
                           ("ctime", -1), ("inode", -1)):
            with self.subTest(field=field), patch.dict(self.item, {field: bad}), self.assertRaises(ValueError):
                self.stage(self.before)
        for field, bad in (("tag_id", 55), ("tag_name", "old"), ("state", "promoted")):
            with self.subTest(field=field), patch.dict(self.item["tags"][-1], {field: bad}), self.assertRaises(ValueError):
                self.stage(self.before)
        self.item["tags"].append(self.item["tags"][0])
        with self.assertRaises(ValueError):
            self.stage(self.before)
        self.assertFalse(self.before.exists())
        self.assertEqual(self.original, self.app.read_bytes())

    def test_midflight_change_rolls_back(self):
        backup = stage._backup

        def change(*args):
            backup(*args)
            self.cbz.write_bytes(b"new")

        with patch.object(stage, "_backup", change), self.assertRaisesRegex(ValueError, "Archive changed"):
            self.stage(self.before)
        self.assertEqual(self.app.read_bytes(), self.original)
        self.assertEqual(self.metadata, self.lib.read_bytes())

    def test_refuse_invalid_backup_or_implicit_target(self):
        self.before.mkdir()
        with self.assertRaises(FileExistsError):
            self.stage(self.before)
        with self.assertRaises(ValueError):
            stage.stage_batch(self.lib, self.lib, plan=self.plan, apply=self.revert)
        self.assertEqual(self.metadata, self.lib.read_bytes())
        self.stage(self.revert)
        (self.revert / "app.db").write_bytes(b"broken")
        with self.assertRaises(ValueError):
            stage.stage_batch(self.app, self.lib, undo=self.revert)

    def test_manual_alias_added_after_planning(self):
        with closing(sqlite3.connect(self.lib)) as con, con:
            con.execute("INSERT INTO tags VALUES(5, 'Emerald')")
            con.execute("INSERT INTO books_tags_link VALUES(1,5)")
        with self.assertRaisesRegex(ValueError, "Manual tags changed"):
            self.stage(self.before)
        self.assertFalse(self.before.exists())

    def test_stale_id_or_label_cannot_count_as_replay(self):
        self.stage(self.before)
        with closing(sqlite3.connect(self.lib)) as con, con:
            con.execute("UPDATE tags SET name='NewGreen' WHERE id=3")
            con.execute("INSERT INTO tags VALUES(5, 'Green')")
        for tag, name in ((3, "NewGreen"), (5, "Green")):
            self.item["tags"][-1].update(tag_id=tag, tag_name=name)
            with self.assertRaisesRegex(ValueError, "Stale AI tag"):
                self.stage(self.revert)
        self.assertFalse(self.revert.exists())

    def test_no_candidates(self):
        self.item["tags"] = []
        self.assertFalse(self.stage(self.before)["applied"])
        self.assertFalse(self.before.exists())
        self.assertEqual(self.app.read_bytes(), self.original)

    def test_damaged_receipt_is_not_applied(self):
        self.stage(self.before)
        with (self.before / "receipt.json").open("ab") as f:
            f.write(b" ")
        with self.assertRaisesRegex(ValueError, "Damaged batch receipt"):
            stage.stage_batch(self.app, self.lib, undo=self.before, apply=self.revert)
        self.assertFalse(self.revert.exists())
