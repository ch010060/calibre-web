"""A missing ID is simulated by seeding only the app-side references."""
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from werkzeug.exceptions import NotFound

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True), \
        patch.object(cps.config, "config_login_type", 0, create=True):
    from cps import db, helper, kobo_sync_status, opds, shelf, ub, web


class MissingBooksTest(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as con:
            con.execute(text("ATTACH ':memory:' AS calibre"))
            db.Base.metadata.create_all(con)
            ub.Base.metadata.create_all(con)
            con.execute(db.Books.__table__.insert(), [
                dict(id=key, title="Example", sort="E", author_sort="A") for key in (1, 2, 3)])
            con.execute(db.Authors.__table__.insert(), dict(id=1, name="A", sort="A"))
            con.execute(db.books_authors_link.insert(), [dict(book=key, author=1) for key in (1, 2, 3)])
            con.execute(ub.User.__table__.insert(), dict(id=1, name="Reader"))
            con.execute(ub.Shelf.__table__.insert(), [
                dict(id=key, user_id=key, name="Test") for key in (1, 2)])
            con.execute(ub.BookShelf.__table__.insert(), [
                dict(shelf=1, book_id=key, order=key) for key in (1, 2, 99)] +
                [dict(shelf=2, book_id=99, order=1)])
            con.execute(ub.ArchivedBook.__table__.insert(), dict(user_id=1, book_id=3, is_archived=True))
            con.execute(ub.Downloads.__table__.insert(), [
                dict(user_id=1, book_id=key) for key in (99, 99, 99, 3, 3, 2, 1)])
        library = db.CalibreDB()
        self.sql = library.session = sessionmaker(bind=engine)()
        self.addCleanup(self.sql.close)
        library.config = SimpleNamespace(config_restricted_column=0, config_read_column=0,
                                         config_books_per_page=1, config_anonbrowse=1)
        for module, values in [
            (ub, dict(session=self.sql)),
            (web, dict(calibre_db=library, config=library.config)),
            (helper, dict(calibre_db=library, config=library.config)),
            (shelf, dict(calibre_db=library, config=library.config)),
            (opds, dict(calibre_db=library, config=library.config)),
            (kobo_sync_status, dict(calibre_db=library)),
        ]:
            mock = patch.multiple(module, **values)
            mock.start()
            self.addCleanup(mock.stop)

        app = Flask(__name__)
        app.testing = True
        app.secret_key = "fixture"
        login = LoginManager(app)

        @login.request_loader
        def user(_request):
            return SimpleNamespace(id=1, is_authenticated=True, is_anonymous=False, role_admin=lambda: True,
                                   get_view_property=lambda *_: "", check_visibility=lambda _: True,
                                   show_detail_random=lambda: False, filter_language=lambda: "all",
                                   list_denied_tags=lambda: [""], list_allowed_tags=lambda: [""])

        app.add_url_rule("/", "web.index")
        for url, view in [
            ("/read/<int:book_id>", web.toggle_read),
            ("/archive/<int:book_id>", web.toggle_archived),
            ("/bookmark/<int:book_id>/<book_format>", web.set_bookmark),
            ("/add/<int:shelf_id>/<int:book_id>", shelf.add_to_shelf),
            ("/bulk/<int:shelf_id>", shelf.search_to_shelf),
            ("/order/<int:shelf_id>", shelf.order_shelf),
        ]:
            app.add_url_rule(url, view_func=view, methods=["POST"])
        self.app = app
        self.client = app.test_client()

    def test_missing_bookmark(self):
        self.sql.add(ub.Bookmark(book_id=99, user_id=1, format="EPUB", bookmark_key="prior"))
        self.sql.commit()
        for fmt, value in (("CBZ", "10"), ("EPUB", ""), ("EPUB", "new")):
            self.assertEqual(self.client.post("/bookmark/99/" + fmt, data={"bookmark": value}).status_code, 404)
        self.assertEqual(self.sql.query(ub.Bookmark).one().bookmark_key, "prior")

    def test_read_and_archive(self):
        for path in ("/read/99", "/archive/99"):
            self.assertEqual(self.client.post(path).status_code, 404)
        self.assertEqual(self.sql.query(ub.ReadBook).count(), 0)
        self.assertEqual(self.sql.query(ub.KoboReadingState).count(), 0)
        self.assertEqual(self.sql.query(ub.ArchivedBook).count(), 1)
        self.assertEqual(self.client.post("/archive/3").status_code, 200)
        self.assertFalse(self.sql.query(ub.ArchivedBook).one().is_archived)

    def test_add(self):
        headers = {"X-Requested-With": "XMLHttpRequest"}
        self.assertEqual(self.client.post("/add/1/98", headers=headers).status_code, 404)
        self.assertEqual(self.sql.query(ub.BookShelf).count(), 4)
        self.assertEqual(self.client.post("/add/1/3", headers=headers).status_code, 204)

    def test_massadd(self):
        with patch.object(ub, "searched_ids", {1: [98, 3, 1]}), patch.object(shelf, "_", lambda s, **kw: s % kw):
            self.assertEqual(self.client.post("/bulk/1").status_code, 302)
        self.assertEqual([row.book_id for row in self.sql.query(ub.BookShelf).filter_by(shelf=1)
                          .order_by(ub.BookShelf.order)], [1, 2, 99, 3])

    def test_order(self):
        with patch.object(shelf, "render_title_template", return_value="ok"), patch.object(shelf, "_"):
            self.assertEqual(self.client.post("/order/1", data={"1": 2, "2": 1, "99": 3}).status_code, 200)
            self.assertEqual(self.client.post("/order/1", data={"1": 2, "2": 1}).status_code, 200)
            self.assertEqual(self.client.post("/order/1", data={"1": 1}).status_code, 409)
        order = {row.book_id: row.order for row in self.sql.query(ub.BookShelf).filter_by(shelf=1)}
        self.assertEqual(order, {1: 2, 2: 1, 99: 99})

    def test_shelf_reads(self):
        with self.app.test_request_context(), patch.object(shelf, "_"), \
                patch.object(shelf, "render_title_template") as html, patch.object(opds, "render_xml_template") as xml:
            shelf.render_show_shelf(1, 1, 1, "order")
            opds.feed_shelf("1")
            for renderer in (html, xml):
                self.assertEqual(renderer.call_args.kwargs["pagination"].total_count, 2)
                self.assertEqual([entry[0].id for entry in renderer.call_args.kwargs["entries"]], [1])
        self.assertEqual(self.sql.query(ub.BookShelf).filter_by(book_id=99).count(), 2)

    def test_hot(self):
        with patch.object(opds, "render_xml_template") as render:
            for offset in (0, 1):
                with self.app.test_request_context("/?offset=" + str(offset)):
                    opds.feed_hot()
                    self.assertEqual(render.call_args.kwargs["pagination"].total_count, 2)
                    self.assertEqual([entry[0].id for entry in render.call_args.kwargs["entries"]], [offset + 1])
        self.assertEqual(self.sql.query(ub.Downloads).count(), 7)

    def test_download_list(self):
        with self.app.test_request_context(), patch.object(web, "_"), patch.object(web, "render_title_template") as render:
            web.download_list.__wrapped__()
            self.assertEqual([row.count for row in render.call_args.kwargs["entries"]], [2])

    def test_sync(self):
        self.sql.add_all(ub.KoboSyncedBooks(book_id=key, user_id=1) for key in (2, 99))
        self.sql.commit()
        with self.app.test_request_context():
            kobo_sync_status.update_on_sync_shelfs(1)
        self.assertEqual({row.book_id for row in self.sql.query(ub.ArchivedBook)}, {2, 3})

    def test_missing_rating(self):
        with self.app.test_request_context(), self.assertRaises(NotFound):
            web.render_ratings_books(1, "99", ([], "new"))
