"""Run cleanup against synthetic account data and an in-memory catalog."""

import sqlite3
import unittest
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from werkzeug.exceptions import NotFound

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import book_cleanup, editbooks, ub


class BookCleanupTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        ub.Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        conn = self.session.connection().connection
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("ATTACH ':memory:' AS catalog")
        conn.execute("CREATE TABLE catalog.books (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO catalog.books VALUES (1)")
        for uid in (5, 6):
            self.session.execute(ub.User.__table__.insert(), dict(id=uid, name="reader" + str(uid),
                                                                   email="reader{}@example.test".format(uid)))
            self.session.execute(ub.Shelf.__table__.insert(), {"id": uid, "user_id": uid, "name": "Manual"})
            self.session.execute(ub.SmartShelf.__table__.insert(), {"user_id": uid, "name": "Smart", "rules_json": "{}"})
            self.session.execute(ub.ShelfPreference.__table__.insert(),
                                 {"user_id": uid, "kind": "manual", "reference": str(uid)})
            for key in (1, 2):
                self.session.execute(ub.AITag.__table__.insert(),
                                     dict(book_id=key, book_uuid=str(key), tag_id=uid, tag_name="label" + str(uid)))
                params = dict(user_id=uid, book_id=key)
                for model in (ub.ReadBook, ub.ArchivedBook, ub.Bookmark, ub.Downloads, ub.KoboSyncedBooks,
                              ub.PersonalShelf, ub.HomeSignal):
                    self.session.execute(model.__table__.insert(), params)
                self.session.execute(ub.ComicSpread.__table__.insert(),
                                     dict(params, format="cbz", archive="archive", version=1))
                self.session.execute(ub.ComicHistory.__table__.insert(),
                                     dict(params, format="cbz", visit=1, sequence=1, page=1, total=3, finished=False))
                self.session.execute(ub.ReadingActivity.__table__.insert(),
                                     dict(params, book_uuid=str(key), format="cbz", visit=1, sequence=1,
                                          start_ms=1, end_ms=2001, segments=[[1, 2001, [1]]],
                                          device="tablet", mode="single"))
                self.session.execute(ub.PageFavorite.__table__.insert(),
                                     dict(params, format="cbz", book_uuid=str(key), name="p", page=1,
                                          revision="v", digest="d"))
                # Use unrelated state IDs: child ownership must be resolved via the state table.
                state = uid * 100 + key
                self.session.execute(ub.KoboReadingState.__table__.insert(), dict(params, id=state))
                for child in (ub.KoboBookmark, ub.KoboStatistics):
                    self.session.execute(child.__table__.insert(), {"kobo_reading_state_id": state})
            self.session.execute(ub.BookShelf.__table__.insert(), {"shelf": uid, "book_id": 2})
        self.session.commit()
        self.conn = self.session.connection().connection
        self.counts = dict.fromkeys(book_cleanup.BOOK_TABLES + book_cleanup.KOBO_CHILDREN, 2)

    def test_model_coverage(self):
        tables = ub.Base.metadata.tables.values()
        self.assertEqual({table.name for table in tables if "book_id" in table.c}, set(book_cleanup.BOOK_TABLES))
        self.assertEqual({table.name for table in tables if "kobo_reading_state_id" in table.c},
                         set(book_cleanup.KOBO_CHILDREN))

    def test_missing_ids(self):
        self.conn.executemany("INSERT INTO bookmark (user_id,book_id) VALUES (5,?)",
                              [(3,), (None,), (0,), (-1,), ("invalid",)])
        self.assertEqual(book_cleanup.missing_ids(self.conn), {2, 3})
        self.conn.execute("INSERT INTO catalog.books VALUES (2)")
        self.assertEqual(book_cleanup.missing_ids(self.conn), {3})

    def test_cleanup(self):
        before = book_cleanup.count_books(self.conn, [1])
        self.assertEqual(book_cleanup.count_books(self.conn, [2, 2]), self.counts)
        self.assertEqual(book_cleanup.cleanup_books(self.conn, [2, 2]), self.counts)
        self.assertFalse(any(book_cleanup.cleanup_books(self.conn, [2]).values()))
        self.assertEqual(book_cleanup.count_books(self.conn, [1]), before)
        self.assertFalse(book_cleanup.missing_ids(self.conn))
        self.assertEqual(self.conn.execute("SELECT id FROM catalog.books").fetchall(), [(1,)])
        for model in (ub.User, ub.Shelf, ub.SmartShelf, ub.ShelfPreference):
            self.assertEqual(self.session.query(model).count(), 2)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_rollback(self):
        book_cleanup.cleanup_books(self.conn, [2])
        self.assertTrue(self.conn.in_transaction)
        self.conn.rollback()
        self.assertEqual(book_cleanup.count_books(self.conn, [2]), self.counts)

    def test_batches(self):
        self.assertFalse(any(book_cleanup.cleanup_books(self.conn, []).values()))
        self.conn.executemany("INSERT INTO downloads (user_id, book_id) VALUES (6,?)", [(i,) for i in range(3, 1100)])
        keys = book_cleanup.missing_ids(self.conn)
        self.assertEqual(len(keys), 1098)
        self.counts["downloads"] += 1097
        self.assertEqual(book_cleanup.count_books(self.conn, iter(keys)), self.counts)
        self.assertEqual(book_cleanup.cleanup_books(self.conn, keys), self.counts)
        self.assertFalse(book_cleanup.missing_ids(self.conn))

    def test_invalid_ids(self):
        for value in (True, "2", None, 0, -1, 2**63):
            with self.subTest(value=value), self.assertRaises(ValueError):
                book_cleanup.cleanup_books(self.conn, [1, 2, value])
        self.assertEqual(book_cleanup.count_books(self.conn, [2]), self.counts)

    def test_web(self):
        other = book_cleanup.count_books(self.conn, [1])
        # Include an unflushed ORM addition in the same transaction.
        self.session.add(ub.Bookmark(user_id=5, book_id=2, format="cbz"))
        book = SimpleNamespace(authors=[], tags=[], series=[], languages=[], publishers=[])
        with patch.object(ub, "session", self.session), patch.object(editbooks, "calibre_db", MagicMock()), \
                patch.object(editbooks, "modify_database_object"):
            editbooks.delete_whole_book(2, book)
        conn = self.session.connection().connection
        self.assertFalse(any(book_cleanup.count_books(conn, [2]).values()))
        self.assertEqual(book_cleanup.count_books(conn, [1]), other)

    def test_web_failure(self):
        self.conn.execute("CREATE TRIGGER deny_cleanup BEFORE DELETE ON downloads "
                          "BEGIN SELECT RAISE(ABORT, 'test failure'); END")
        with patch.object(ub, "session", self.session), self.assertRaises(sqlite3.IntegrityError):
            editbooks.delete_whole_book(2, None)
        self.assertEqual(book_cleanup.count_books(self.session.connection().connection, [2]), self.counts)

    def test_missing_edit(self):
        app = Flask(__name__)
        with app.test_request_context("/", method="POST", data={"pk": "2", "value": "True"}), \
                patch.object(editbooks, "calibre_db", MagicMock()) as library, \
                patch.object(editbooks, "change_archived_books") as archive:
            library.get_book.return_value = None
            with self.assertRaises(NotFound):
                editbooks.edit_list_book.__wrapped__.__wrapped__("is_archived")
            archive.assert_not_called()
            library.session.commit.assert_not_called()
