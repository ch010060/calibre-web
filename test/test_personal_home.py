"""Exercise the home routes using only synthetic metadata and isolated accounts."""
import json
import re
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask, g, render_template
from flask_login import LoginManager, current_user
from sqlalchemy import create_engine, text
from sqlalchemy.orm import scoped_session, sessionmaker

import cps
from cps import constants, db, home_history, ub

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import personal_home as home, web


class HomeTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.engine = create_engine("sqlite:///{}".format(self.root / "metadata.db"))
        self.addCleanup(self.engine.dispose)
        store = create_engine("sqlite://")
        self.addCleanup(store.dispose)
        ub.Base.metadata.create_all(store)
        self.session = scoped_session(sessionmaker(bind=store))
        catalog = scoped_session(sessionmaker(bind=self.engine))
        self.addCleanup(catalog.remove)
        self.addCleanup(self.session.remove)
        self.addCleanup(home._catalog.cache_clear)
        for uid in (1, 2):
            self.session.add(ub.User(id=uid, name="Fixture %d" % uid, email="%d@example.invalid" % uid,
                                     role=constants.ROLE_VIEWER if uid == 1 else 0, locale="zh_Hant_TW"))
        self.session.add(ub.Bookmark(user_id=1, book_id=1, format="CBZ", bookmark_key="6"))
        self.session.commit()
        with self.engine.begin() as conn:
            conn.execute(text("CREATE TABLE books(id INTEGER PRIMARY KEY, title TEXT, timestamp INTEGER)"))
            conn.execute(text("CREATE TABLE data(book INTEGER, format TEXT)"))
            for key, tab in (("author", "authors"), ("publisher", "publishers"),
                             ("series", "series"), ("tag", "tags")):
                conn.execute(text(f"CREATE TABLE {tab}(id INTEGER PRIMARY KEY, name TEXT)"))
                conn.execute(text(f"CREATE TABLE books_{tab}_link(book INTEGER, {key} INTEGER)"))
            for k in range(1, 34):
                title = "Demo Almanac 20%02d 年 12 月號" % k if k == 1 else "Invented Book %d" % k
                if k == 2:
                    title = "Demo Almanac 2002 年 1 月號"
                conn.execute(text("INSERT INTO books VALUES(:k,:title,:k)"), {"k": k, "title": title})
                conn.execute(text("INSERT INTO data VALUES(:k,'CBZ')"), {"k": k})
                conn.execute(text("INSERT INTO authors VALUES(:k,:name)"),
                             {"k": k, "name": "Magazine" if k < 3 else "Test writer %d" % k})
                conn.execute(text("INSERT INTO books_authors_link VALUES(:k,:k)"), {"k": k})
        app = Flask(__name__, template_folder=str(Path(cps.__file__).parent / "templates"))
        app.testing = True
        setup = patch.object(cps.config, "config_anonbrowse", 0, create=True)
        setup.start()
        self.addCleanup(setup.stop)
        login = LoginManager(app)
        login.request_loader(lambda req: self.session.query(ub.User).filter_by(
            id=int(req.headers.get("X-Account", "1"))).first())
        app.before_request(lambda: setattr(g, "current_theme", 1))
        self.client = app.test_client()
        self.denied = {33}
        library = SimpleNamespace(engine=self.engine, session=catalog,
                                  common_filters=lambda: db.Books.id.notin_(list(self.denied)))
        for obj, attr, val in ((ub, "session", self.session), (home, "_", str), (home, "calibre_db", library),
                               (home, "config", SimpleNamespace(config_calibre_dir=str(self.root))),
                               (home_history, "_page_counts", lambda keys: {1: 20}),
                               (home, "render_title_template", self.template)):
            p = patch.object(obj, attr, val)
            p.start()
            self.addCleanup(p.stop)
        app.add_url_rule("/", "web.index", web.index, defaults={"page": 1})
        app.add_url_rule("/reading-history", "web.reading_history", web.reading_history)
        app.add_url_rule("/ajax/personal-home", "web.home_action", web.home_action, methods=["POST"])
        for route, endpoint in (("/cover/<int:book_id>/<resolution>", "get_cover"),
                                ("/book/<int:book_id>", "show_book"),
                                ("/read/<int:book_id>/<book_format>", "read_book"),
                                ("/<data>/<sort_param>", "books_list")):
            app.add_url_rule(route, "web." + endpoint, lambda **kw: "fixture")
        app.jinja_env.globals.update(_=str, csrf_token=lambda: "fixture")
        for name in ("shortentitle", "get_cover_srcset", "get_series_srcset", "cache_timestamp",
                     "last_modified", "url_for_other_page"):
            app.jinja_env.filters[name] = lambda value, *args: value

    @staticmethod
    def template(name, **context):
        g.user = current_user
        def path(endpoint, **values):
            from flask import url_for
            if endpoint in ("web.index", "web.get_cover", "web.show_book", "web.read_book",
                            "web.books_list", "web.reading_history", "web.home_action", "static"):
                return url_for(endpoint, **values)
            return "/" + endpoint
        return render_template(name, instance="Library", sidebar=[], url_for=path, **context)

    def payload(self, url="/", uid=1):
        response = self.client.get(url, headers={"X-Account": str(uid)})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        state = re.search(r'id="ph-state">(.+?)</script>', response.get_data(as_text=True), re.S)
        return json.loads(state[1])["payload"]

    def post(self, action, uid=1, **values):
        return self.client.post("/ajax/personal-home", json=dict(action=action, **values),
                                headers={"X-Account": str(uid)})

    def test_reader_access_and_legacy_monthly_continuation(self):
        page = self.payload()
        shelves = page["shelves"]
        self.assertEqual(shelves["reading"][0]["reader"], "/read/1/cbz?p=7")
        self.assertIsNone(shelves["reading"][0]["when"])
        self.assertFalse(page["settings"]["enabled"]["recent"])
        self.assertEqual(shelves["suggested"][0]["id"], 2)
        self.assertFalse(self.payload(uid=2)["shelves"]["reading"])
        self.assertIsNone(self.payload(uid=2)["shelves"]["added"][0]["reader"])
        self.assertEqual(self.post("hide", id=1).status_code, 200)
        self.assertEqual(self.payload()["shelves"]["reading"], [])
        self.assertEqual(self.payload("/reading-history")["history"][0]["page"], 7)
        self.assertEqual(self.post("unhide", id=1).status_code, 200)
        self.assertEqual(self.payload()["shelves"]["reading"][0]["page"], 7)

    def test_permissions_refresh_and_feedback(self):
        page = self.payload()["shelves"]
        ids = [b["id"] for b in page["suggested"]]
        fresh = {b["id"] for b in page["added"]}
        self.assertFalse(set(ids) & (fresh | {1, 33}))
        self.assertEqual(self.post("expose", ids=ids).status_code, 200)
        self.assertEqual(self.post("dismiss", id=ids[0]).status_code, 200)
        self.assertEqual(self.post("expose", ids=ids).status_code, 200)
        self.assertEqual(self.session.query(ub.HomeSignal).filter_by(book_id=ids[0]).one().impressions, 1)
        self.assertNotIn(ids[0], [b["id"] for b in self.payload()["shelves"]["suggested"]])
        self.assertFalse(self.session.query(ub.HomeSignal).filter_by(user_id=2).count())
        new = self.post("refresh", exclude=ids, offset=1).json["books"]
        self.assertFalse(set(ids) & {b["id"] for b in new})
        self.denied.add(2)
        self.assertNotIn(2, [b["id"] for b in self.payload()["shelves"]["suggested"]])
        for action in ("hide", "similar", "done", "reduce", "dismiss"):
            self.assertEqual(self.post(action, id=2).status_code, 404)
        self.assertEqual(self.post("refresh", exclude=[{}]).status_code, 400)
        self.assertEqual(self.post("refresh", offset=-1).status_code, 400)

    def test_preferences_and_library_revision(self):
        settings = self.payload()["settings"]
        settings["order"].reverse()
        settings["density"] = "large"
        self.assertEqual(self.post("settings", settings=settings).status_code, 200)
        self.assertEqual(self.payload()["settings"], settings)
        self.assertNotEqual(self.payload(uid=2)["settings"], settings)
        settings["order"].append("bad")
        self.assertEqual(self.post("settings", settings=settings).status_code, 400)
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE books SET title='Fixture updated' WHERE id=32"))
        self.assertEqual(self.payload()["shelves"]["added"][0]["title"], "Fixture updated")
        with patch.object(web, "render_books_list", return_value="books"):
            self.assertEqual(self.client.get("/?sort=stored").data, b"books")

    def test_public_shelves_do_not_become_another_accounts_preferences(self):
        for uid in (1, 2):
            shelf = ub.Shelf(user_id=uid, name="Favorites", is_public=1)
            shelf.books.append(ub.BookShelf(book_id=uid + 3))
            self.session.add(shelf)
        self.session.add(ub.PersonalShelf(user_id=1, book_id=9, favorite_at=datetime.utcnow()))
        self.session.commit()
        for uid in (1, 2):
            settings = self.payload(uid=uid)["settings"]
            settings["enabled"]["favorite"] = True
            self.assertEqual(self.post("settings", uid=uid, settings=settings).status_code, 200)
            cards = self.payload(uid=uid)["shelves"]["favorite"]
            self.assertEqual([item["id"] for item in cards], [9] if uid == 1 else [])

    def test_full_membership_excludes_hidden_and_offscreen_books_from_recommendations(self):
        for key in range(1, 16):
            self.session.add(ub.PersonalShelf(user_id=1, book_id=key, later_at=datetime.utcnow()))
        self.session.add(ub.PersonalShelf(user_id=1, book_id=16, favorite_at=datetime.utcnow()))
        self.session.commit()
        page = self.payload()
        self.assertEqual(page["settings"]["order"][:4], ["reading", "later", "suggested", "added"])
        self.assertEqual(page["counts"]["later"], 14)
        self.assertEqual(page["counts"]["started"], 1)
        self.assertEqual(len(page["shelves"]["later"]), 12)
        self.assertFalse(self.payload(uid=2)["shelves"]["later"])
        prefs = page["settings"]
        prefs["enabled"]["later"] = False
        self.post("settings", settings=prefs)
        updated = self.post("shelves").json
        self.assertEqual(updated["shelves"]["later"], [])
        self.assertTrue(updated["shelves"]["suggested"])
        self.assertTrue(all(b["id"] > 16 for b in updated["shelves"]["suggested"]))

    def test_later_tracks_progress_without_duplicating_the_resume_card(self):
        self.session.add(ub.PersonalShelf(user_id=1, book_id=1, later_at=datetime.utcnow()))
        self.session.commit()
        payload = self.payload()
        self.assertFalse(payload["shelves"]["later"])
        prefs = payload["settings"]
        prefs["enabled"]["reading"] = False
        self.post("settings", settings=prefs)
        self.assertEqual(self.payload()["shelves"]["later"][0]["id"], 1)
        self.session.query(ub.Bookmark).update({"bookmark_key": "0"})
        self.session.commit()
        prefs["enabled"]["reading"] = True
        self.post("settings", settings=prefs)
        shelves = self.payload()["shelves"]
        self.assertFalse(shelves["reading"])
        self.assertEqual(shelves["later"][0]["id"], 1)
