"""Exercise external catalog changes against two independent readers and a private index."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import create_engine

from cps import database_maintenance as dbm, db, meili_sync as sync, ub

if __package__:
    from .test_meili_sync import Service
else:
    from test_meili_sync import Service


class ExternalLibraryChangesTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.catalog = self.root / "metadata.db"
        self.app = self.root / "app.db"
        catalog_engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(self.catalog),
                                       execution_options={"schema_translate_map": {"calibre": None}})
        self.addCleanup(catalog_engine.dispose)
        with catalog_engine.begin() as con:
            db.Base.metadata.create_all(con)
            con.execute(db.Library_Id.__table__.insert(), dict(uuid="demo"))
            con.execute(db.Books.__table__.insert(), [dict(id=i, title="Shared") for i in (1, 2, 3)])
            for model, link, field in ((db.Authors, db.books_authors_link, "author"),
                                       (db.Tags, db.books_tags_link, "tag"),
                                       (db.Publishers, db.books_publishers_link, "publisher")):
                con.execute(model.__table__.insert(), dict(id=1, name="Original"))
                con.execute(link.insert(), {"book": 1, field: 1})
        engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(self.app))
        self.addCleanup(engine.dispose)
        with engine.begin() as con:
            ub.Base.metadata.create_all(con)
            con.exec_driver_sql("CREATE TABLE settings(config_calibre_dir, config_calibre_uuid, "
                                "schedule_auto_maintenance)")
            con.exec_driver_sql("INSERT INTO settings VALUES (?, 'demo', 1)", (str(self.root),))
            for uid in (1, 2):
                con.execute(ub.User.__table__.insert(), dict(id=uid, name=f"reader{uid}", email=f"{uid}@example.test"))
                con.execute(ub.Shelf.__table__.insert(), dict(id=uid, user_id=uid, name="Shelf"))
                for book in (1, 2, 3):
                    ref = dict(book_id=book, user_id=uid)
                    con.execute(ub.BookShelf.__table__.insert(), dict(shelf=uid, book_id=book))
                    con.execute(ub.ReadBook.__table__.insert(), dict(ref, read_status=uid))
                    con.execute(ub.PersonalShelf.__table__.insert(), dict(ref, favorite_at=datetime(2025, 1, uid)))
                    con.execute(ub.ComicHistory.__table__.insert(), dict(
                        ref, format="cbz", visit=1, sequence=book, page=book + uid, total=10, finished=False))
        self.service = Service()
        cfg = SimpleNamespace(config_calibre_dir=str(self.root), config_calibre_uuid="demo",
                              config_meilisearch_host=self.service.host, config_meilisearch_api_key=None,
                              config_meilisearch_index="books", config_use_google_drive=False)
        for obj, key, value in ((sync, "config", cfg), (ub, "app_DB_path", str(self.app)),
                                (sync.meili, "is_enabled", lambda: True), (sync.meili, "requests", self.service)):
            stub = patch.object(obj, key, value)
            stub.start()
            self.addCleanup(stub.stop)
        sync.reconcile("sync")

    def references(self, app, book):
        with closing(sqlite3.connect(app)) as con:
            return [con.execute(f"SELECT * FROM {table} WHERE book_id=? ORDER BY rowid", (book,)).fetchall()
                    for table in ("book_shelf_link", "book_read_link", "personal_shelf", "comic_history")]

    def test_external_add_edit_and_clear_metadata(self):
        original = self.references(self.app, 1)
        with closing(sqlite3.connect(self.catalog)) as con, con:
            con.execute("INSERT INTO books(id, title, series_index, path, flags) VALUES (4, 'Added', '1', '', 1)")
            con.execute("UPDATE books SET title='Revised' WHERE id=1")
        scan, plan = sync.reconcile()
        self.assertEqual((scan["missing"], scan["changed"], scan["stale"]), (1, 1, 0))
        result, _ = sync.reconcile("sync", plan)
        self.assertEqual((result["uploaded"], result["removed"]), (2, 0))
        self.assertEqual(self.service.docs[4]["title"], "Added")
        for table in ("authors", "tags", "publishers"):
            with self.subTest(table=table):
                with closing(sqlite3.connect(self.catalog)) as con, con:
                    con.execute(f"UPDATE {table} SET name=? WHERE id=1", (table + " revised",))
                self.assertEqual(sync.reconcile("sync")[0]["uploaded"], 1)
        self.assertEqual(self.service.docs[1], dict(id=1, title="Revised", authors=["authors revised"],
                                                   tags=["tags revised"], publisher=["publishers revised"],
                                                   comments="", series=[]))
        with closing(sqlite3.connect(self.catalog)) as con, con:
            con.execute("DELETE FROM books_tags_link WHERE book=1")
        self.assertEqual(sync.reconcile("sync")[0]["uploaded"], 1)
        self.assertEqual(self.service.docs[1]["tags"], [])
        self.assertEqual(self.references(self.app, 1), original)

    def test_external_merge_and_delete_keep_only_surviving_reader_data(self):
        before = {key: self.references(self.app, key) for key in (1, 2, 3)}
        for ref in before.values():
            self.assertEqual([len(rows) for rows in ref], [2, 2, 2, 2])
        # Calibre kept ID 1 as the merge target, removed ID 2, then separately deleted ID 3.
        with closing(sqlite3.connect(self.catalog)) as con, con:
            con.execute("UPDATE books SET title='Merged' WHERE id=1")
            con.execute("DELETE FROM books WHERE id IN (2, 3)")
        args = self.app, self.root, "demo"
        result, _ = dbm.maintain(*args, "daily")
        self.assertEqual((result["missing"], result["rows"], result["unknown"]), (2, 16, 0))
        backup = self.root / ".calibre-web-backups" / result["backup"] / "app.db"
        for key in (2, 3):
            self.assertEqual(self.references(backup, key), before[key])
            self.assertFalse(any(self.references(self.app, key)))
        self.assertEqual(self.references(self.app, 1), before[1])
        scan, plan = sync.reconcile()
        self.assertEqual((scan["changed"], scan["stale"], scan["unknown"]), (1, 2, 0))
        result, _ = sync.reconcile("sync", plan)
        self.assertEqual((result["uploaded"], result["removed"]), (1, 2))
        self.assertEqual(set(self.service.docs), {1})
        self.assertEqual(self.service.docs[1]["title"], "Merged")
        self.assertEqual(dbm.maintain(*args, "daily")[0]["rows"], 0)
        writes = len(self.service.writes)
        sync.reconcile("sync")
        self.assertEqual(len(self.service.writes), writes)
