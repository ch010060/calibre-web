"""Isolated SQL regression tests for the homepage, OPDS and shelf menus."""
import unittest
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask, g, render_template_string
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

import cps

# Importing admin also initializes the optional Drive mapping.
with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import admin, db, ub


class CustomRead(db.declarative_base()):
    __tablename__ = "custom_column_1"
    id = db.Column(db.Integer, primary_key=True)
    book = db.Column(db.Integer)
    value = db.Column(db.Boolean)


class IndexPerformanceTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text("ATTACH ':memory:' AS calibre"))
            db.Base.metadata.create_all(connection)
            for model in (ub.ArchivedBook, ub.ReadBook, ub.Shelf, CustomRead):
                model.__table__.create(connection)
            connection.execute(CustomRead.__table__.insert(), [dict(book=1, value=v) for v in (True, False)])
            connection.execute(db.Books.__table__.insert(), [
                dict(id=i, title=str(i), author_sort="A") for i in range(1, 6)
            ])
            connection.execute(db.Authors.__table__.insert(), dict(id=1, name="A", sort="A"))
            connection.execute(db.books_authors_link.insert(), [dict(book=i, author=1) for i in range(1, 6)])
            connection.execute(ub.ReadBook.__table__.insert(), [
                dict(user_id=7, book_id=1, read_status=status) for status in (0, 0, 1)
            ])
            connection.execute(ub.ArchivedBook.__table__.insert(), [
                dict(user_id=7, book_id=2, is_archived=True),
                dict(user_id=8, book_id=3, is_archived=True),
            ])
            connection.execute(db.books_series_link.insert(), [
                dict(book=1, series=1), dict(book=1, series=2),
            ])
        self.library = db.CalibreDB()
        self.library.config = SimpleNamespace(config_books_per_page=2, config_restricted_column=0)
        self.library.session = sessionmaker(bind=engine)()
        self.addCleanup(self.library.session.close)
        self.user = SimpleNamespace(id=7, is_authenticated=False, show_detail_random=lambda: False,
                                    filter_language=lambda: "all", list_denied_tags=lambda: [""],
                                    list_allowed_tags=lambda: [""])
        for obj, attr, value in [(db, "current_user", self.user), (ub, "session", self.library.session),
                                 (admin, "current_user", self.user)]:
            mock = patch.object(obj, attr, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.statements = []
        event.listen(engine, "before_cursor_execute", lambda conn, cursor, sql, *args: self.statements.append(sql))

    def test_only_load_the_requested_page(self):
        loaded = []
        event.listen(self.library.session, "loaded_as_persistent",
                     lambda session, obj: loaded.append(obj.id) if isinstance(obj, db.Books) else None)
        entries, _, page = self.library.fill_indexpage(2, 0, db.Books, True, [db.Books.id])
        self.assertEqual(page.total_count, 4)
        self.assertEqual([entry.id for entry in entries], [4, 5])
        self.assertEqual(loaded, [4, 5])

    def test_count_distinct_book_and_status_tuples_after_filters(self):
        # The first book has duplicate series links and two distinct read states.
        entries, _, page = self.library.fill_indexpage(
            1, 20, db.Books, db.Books.id <= 3, [db.Books.id], True, 0,
            db.books_series_link, db.Books.id == db.books_series_link.c.book, db.Series)
        self.assertEqual(page.total_count, 3)
        self.assertCountEqual([(row.Books.id, row.read_status) for row in entries],
                              [(1, 0), (1, 1), (3, None)])

    def test_archives_and_custom_read_column(self):
        with patch.dict(db.cc_classes, {1: CustomRead}):
            entries, _, page = self.library.fill_indexpage_with_archived_books(
                1, db.Books, 20, db.Books.id <= 2, [db.Books.id], True, True, 1)
        self.assertEqual(page.total_count, 3)
        self.assertEqual(len(entries), page.total_count)
        self.assertTrue(entries[-1].is_archived)

    def test_missing_read_column_still_counts_visible_books(self):
        with patch.object(db.log, "error") as log:
            entries, _, page = self.library.fill_indexpage(1, 20, db.Books, True, [db.Books.id], True, 999)
        log.assert_called_once()
        self.assertEqual(page.total_count, 4)
        self.assertEqual([row.Books.id for row in entries], [1, 3, 4, 5])

    def test_tag_permissions_apply_to_count_and_results(self):
        session = self.library.session
        session.execute(db.Tags.__table__.insert(), [dict(id=1, name="allowed"), dict(id=2, name="denied")])
        session.execute(db.books_tags_link.insert(), [
            dict(book=book, tag=tag) for book, tag in [(1, 1), (1, 2), (2, 1), (3, 1)]
        ])
        self.user.list_allowed_tags = lambda: ["allowed"]
        self.user.list_denied_tags = lambda: ["denied"]
        entries, _, page = self.library.fill_indexpage(1, 20, db.Books, True, [db.Books.id], True)
        self.assertEqual(page.total_count, 1)
        self.assertEqual([row.Books.id for row in entries], [3])

    def test_shelves_loaded_once_per_request_and_only_when_needed(self):
        app = Flask(__name__)
        self.library.session.add_all([ub.Shelf(user_id=owner, name=name, is_public=public)
                                      for owner, name, public in [(7, "a", 0), (8, "b", 0), (9, "c", 1)]])
        self.library.session.commit()
        settings = SimpleNamespace(config_public_reg=False, config_anonbrowse=False, config_uploading=False,
                                   config_theme=0, config_authors_max=1, db_configured=True)
        with patch.object(admin, "config", settings), patch.object(ub, "check_user_session", return_value=True):
            for user_id, expected in [(7, "ac"), (8, "bc"), (10, "c")]:
                self.user.id = user_id
                self.statements.clear()
                with app.test_request_context("/"):
                    admin.before_request()
                    self.assertEqual(self.statements, [])
                    self.assertEqual(len(g.shelves_access), len(expected))
                    self.assertEqual(render_template_string(
                        "{% for s in g.shelves_access %}{{ s.name }}{% endfor %}"), expected)
                    self.assertEqual(len(self.statements), 1)
