"""Two isolated accounts, synthetic metadata, no production database."""
import datetime
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import db, home_history, personal_shelves, ub, web


class PersonalShelvesTest(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as con:
            con.execute(text("ATTACH ':memory:' AS calibre"))
            db.Base.metadata.create_all(con)
            ub.Base.metadata.create_all(con)
            con.execute(db.Books.__table__.insert(), [
                dict(id=i, title="Example %d" % i, sort="X", author_sort="A", series_index=1)
                for i in range(1, 7)])
            con.execute(db.Data.__table__.insert(), [
                dict(book=i, format="EPUB" if i == 5 else "CBZ", name="Example", uncompressed_size=1)
                for i in range(1, 7)])
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        self.library = db.CalibreDB()
        self.library.session = self.session
        self.library.config = SimpleNamespace(config_restricted_column=0)
        for obj, attr, value in ((ub, "session", self.session), (personal_shelves, "calibre_db", self.library),
                                 (home_history, "config", SimpleNamespace(config_read_column=0))):
            p = patch.object(obj, attr, value)
            p.start()
            self.addCleanup(p.stop)
        app = Flask(__name__)
        app.testing = True
        login = LoginManager(app)

        @login.request_loader
        def user(req):
            uid = int(req.headers.get("X-Account", "1"))
            return SimpleNamespace(id=uid, is_authenticated=True, is_anonymous=uid == 0,
                                   role_viewer=lambda: True, filter_language=lambda: "all", list_denied_tags=lambda: [""],
                                   list_allowed_tags=lambda: [""])

        app.add_url_rule("/", "web.personal_shelves_api", web.personal_shelves_api, methods=["GET", "POST"])
        self.client = app.test_client()

    def change(self, book, kind="later", active=True, uid=1):
        return self.client.post("/", headers={"X-Account": str(uid)},
                                json={"kind": kind, "active": active, "id": book})

    def snapshot(self, uid=1):
        response = self.client.get("/", headers={"X-Account": str(uid)})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        return response.json

    def test_independent_flags_order_and_account(self):
        self.assertEqual(self.change(1).json["later"], [1])
        stamp = self.session.query(ub.PersonalShelf).one().later_at
        self.assertEqual(self.change(1, "favorite").json["favorite"], [1])
        self.change(5)
        self.assertEqual(self.change(1).json["later"], [5, 1])
        self.assertEqual(self.session.query(ub.PersonalShelf).filter_by(book_id=1).one().later_at, stamp)
        self.assertEqual(self.snapshot(2)["later"], [])
        self.change(1, uid=2)
        self.assertEqual(self.change(1, active=False).json["favorite"], [1])
        self.assertEqual(self.snapshot()["later"], [5])
        self.assertEqual(self.snapshot(2)["later"], [1])
        self.assertEqual(self.snapshot(2)["favorite"], [])
        self.change(1, "favorite", False)
        self.assertIsNone(self.session.query(ub.PersonalShelf).filter_by(user_id=1, book_id=1).first())

    def test_stale_page_cannot_read_or_change_another_account(self):
        headers = {"X-Account": "2", "X-Library-Account": "1"}
        self.assertEqual(self.client.get("/", headers=headers).status_code, 409)
        result = self.client.post("/", headers=headers, json=dict(id=1, kind="favorite", active=True))
        self.assertEqual(result.status_code, 409)
        self.assertFalse(self.session.query(ub.PersonalShelf).count())
        headers["X-Library-Account"] = "2"
        self.assertEqual(self.client.get("/", headers=headers).status_code, 200)

    def test_visibility_public_names_and_custom_counts(self):
        for shelf_id, owner, public in ((1, 1, 1), (2, 2, 0), (3, 1, 0)):
            shelf = ub.Shelf(id=shelf_id, user_id=owner, name="Favorites", is_public=public)
            shelf.books.extend(ub.BookShelf(book_id=i) for i in (1, 2))
            self.session.add(shelf)
        self.change(2)
        self.session.add(ub.ArchivedBook(user_id=1, book_id=2, is_archived=True))
        self.session.commit()
        self.assertEqual(self.snapshot(), dict(favorite=[], later=[], reading=[], custom=[dict(id=3, count=1)]))
        self.assertEqual(self.change(2).status_code, 404)
        self.assertEqual(self.change(2, uid=2).json["custom"], [dict(id=2, count=2)])
        self.assertEqual(self.session.query(ub.BookShelf).count(), 6)

    def test_reject_invalid_or_anonymous_writes(self):
        self.assertEqual(self.change(1, uid=0).status_code, 403)
        self.assertEqual(self.client.get("/", headers={"X-Account": "0"}).status_code, 403)
        self.assertEqual(self.change(999).status_code, 404)
        for book, kind, active in ((False, "later", True), (2**64, "later", True),
                                   (1, "custom", True), (1, "favorite", "false")):
            self.assertEqual(self.change(book, kind, active).status_code, 400)
        self.assertEqual(self.client.post("/", json=dict(id=1, kind="later", active=True, uid=2)).status_code, 400)
        self.assertFalse(self.session.query(ub.PersonalShelf).count())

    def test_current_position_and_legacy_visibility(self):
        for i in range(1, 7):
            self.session.add(ub.Bookmark(user_id=1, book_id=i, format="CBZ", bookmark_key="5"))
        self.session.add(ub.HomeSignal(user_id=1, book_id=2, hidden=True))
        self.session.add(ub.ReadBook(user_id=1, book_id=4, read_status=ub.ReadBook.STATUS_FINISHED))
        for i, page in ((1, 7), (3, 1)):
            self.session.add(ub.ComicHistory(user_id=1, book_id=i, format="cbz", visit=20, sequence=1,
                                             page=page, total=12, finished=False, updated_at=datetime.datetime.utcnow()))
        self.session.commit()
        self.assertEqual(self.snapshot()["reading"], [1, 6])
        self.assertEqual(self.snapshot(2)["reading"], [])
        home_history.finish(1, 1)
        self.session.commit()
        self.assertEqual(self.snapshot()["reading"], [6])

    def test_accepted_completion_only_clears_own_later(self):
        self.change(1)
        self.change(1, "favorite")
        self.change(1, uid=2)
        state = dict(visit=100, sequence=2, page=8, total=12, finished=False)
        self.assertTrue(home_history.save(1, 1, "cbz", state))
        self.session.commit()
        self.assertFalse(home_history.save(1, 1, "cbz", dict(state, sequence=1, finished=True)))
        self.assertEqual(self.snapshot()["later"], [1])
        self.assertTrue(home_history.save(1, 1, "cbz", dict(state, sequence=3, finished=True)))
        self.session.commit()
        self.assertEqual(self.snapshot(), dict(favorite=[1], later=[], reading=[], custom=[]))
        self.assertEqual(self.snapshot(2)["later"], [1])
        finished_at = self.session.query(ub.ComicHistory).one().updated_at
        self.change(1)
        self.assertFalse(home_history.save(1, 1, "cbz", dict(state, sequence=3, finished=True)))
        self.assertEqual(self.snapshot()["later"], [1])
        self.assertTrue(home_history.save(1, 1, "cbz", dict(state, visit=101, sequence=1, finished=True)))
        self.session.commit()
        self.assertEqual(self.session.query(ub.ComicHistory).one().updated_at, finished_at)
        self.assertEqual(self.snapshot(), dict(favorite=[1], later=[], reading=[], custom=[]))
        self.change(1)
        home_history.finish(1, 1)
        self.session.commit()
        self.assertEqual(self.snapshot()["later"], [])
        self.assertEqual(self.snapshot(2)["later"], [1])
