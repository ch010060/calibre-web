"""Comic reader preferences in a synthetic, in-memory account database."""
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import constants, ub, web


class ReaderPreferencesTest(TestCase):
    url = "/ajax/reader-preferences"

    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        ub.Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        session = patch.object(ub, "session", self.session)
        session.start()
        self.addCleanup(session.stop)
        for uid, role in enumerate((constants.ROLE_VIEWER, constants.ROLE_VIEWER, 0,
                                    constants.ROLE_ANONYMOUS | constants.ROLE_VIEWER), 1):
            self.session.add(ub.User(id=uid, name=f"Demo {uid}", email=f"{uid}@example.invalid", role=role))
        self.session.commit()
        app = Flask(__name__)
        app.testing = True
        login = LoginManager(app)
        login.request_loader(lambda req: self.session.query(ub.User).filter_by(
            id=int(req.headers.get("X-Account", "1"))).first())
        app.add_url_rule(self.url, "web.reader_preferences_api", web.reader_preferences_api, methods=["POST"])
        app.add_url_rule("/read/<int:book_id>/<book_format>", "web.read_book", web.read_book)
        app.add_url_rule("/book/<int:book_id>", "web.show_book", web.show_book)
        self.client = app.test_client()

    def post(self, uid=1, **values):
        return self.client.post(self.url, json={"account": uid, "action": "get", "visit": 100, "sequence": 1, **values},
                                headers={"X-Account": str(uid)})

    def test_late_request_cannot_undo_final_save_or_block_other_readers(self):
        final = {"theme": "light", "cacheMiB": 512}
        self.post(action="save", settings=final, sequence=2)
        self.post(action="save", settings={"direction": 1}, visit=99)
        late = self.post(action="save", settings={"theme": "dark"})
        self.assertEqual(late.json["settings"], dict(final, direction=1))
        self.assertEqual(self.post(action="save", settings=final, sequence=False).status_code, 400)
        self.assertEqual(self.post(action="save", settings=final, visit=0).status_code, 400)
        for visit in range(101, 144):
            self.post(action="save", settings=final, visit=visit)
        user = self.session.query(ub.User).filter_by(id=1).one()
        self.assertLessEqual(len(user.view_settings["comic_reader"]["_order"]), 32)

    def test_patch_merges_with_a_newer_device_and_preserves_nonreader_preferences(self):
        # Simulate a second device saving while this request still holds the old ORM object.
        self.session.expire_on_commit = False
        stale = self.session.query(ub.User).filter_by(id=1).one()
        home = {"sizes": {"tablet": 160}}
        table = ub.User.__table__
        self.session.execute(table.update().where(table.c.id == 1).values(
            view_settings={"personal_home": home, "comic_reader": {"direction": 1}}))
        self.assertEqual(stale.view_settings, {})
        saved = self.post(action="save", settings={"pageDisplay": 2, "descreen": False})
        self.assertEqual(saved.json, {"account": 1, "settings": {"direction": 1, "pageDisplay": 2, "descreen": False}})
        self.assertTrue(saved.cache_control.no_store)
        self.assertEqual(stale.view_settings["personal_home"], home)
        self.assertEqual(self.post().json, saved.json)
        self.assertEqual(self.post(uid=2).json, {"account": 2, "settings": {}})

    def test_end_action_preserves_old_modes_and_rejects_unknown_actions(self):
        for action in (0, 1, 2, 3):
            result = self.post(action="save", settings={"autoClose": action}, sequence=action + 1)
            self.assertEqual(result.json["settings"]["autoClose"], action)
        for invalid in (-1, 4, "3", False):
            self.assertEqual(self.post(action="save", settings={"autoClose": invalid}).status_code, 400)

    def test_all_reader_fields_round_trip(self):
        settings = dict(hflip=True, vflip=False, rotateTimes=3, fitMode=78, theme="dark", direction=1,
                        scrollbar=0, arrow=0, wheelflip=1, autoClose=1, autoFullscreen=1, pageDisplay=2,
                        descreen=False, resampling="step", prefetch=20, cacheMiB=512, upscaleMode="ai",
                        dipMode="autolevels")
        self.assertEqual(self.post(action="save", settings=settings).status_code, 200)
        self.session.close()
        self.assertEqual(self.post().json["settings"], settings)
        self.assertIs(self.post().json["settings"]["descreen"], False)

    def test_rejects_invalid_or_stale_requests_without_partial_changes(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self.post(uid=3).status_code, 403)
        self.assertEqual(self.post(uid=4).status_code, 403)
        self.assertEqual(self.post(uid=99).status_code, 401)
        self.assertEqual(self.post(account=True).status_code, 400)
        self.assertEqual(self.post(account=2).status_code, 409)
        self.assertEqual(self.post(account=2, action="save", settings={"theme": "dark"}).status_code, 409)
        self.assertEqual(self.client.post(self.url, json={"action": "get"}).status_code, 400)
        for patch_data in (None, [], {}, {"direction": True}, {"rotateTimes": 4}, {"fitMode": 0},
                           {"cacheMiB": 64}, {"prefetch": 21}, {"descreen": 0}, {"pageDisplay": 1.0},
                           {"theme": "dark", "unknown": 1}, {"theme": []}, {"dipMode": "auto"}):
            with self.subTest(settings=patch_data):
                self.assertEqual(self.post(action="save", settings=patch_data).status_code, 400)
        self.assertEqual(self.post().json["settings"], {})
        self.assertEqual(self.post(uid=2).json["settings"], {})

    def test_opening_comics_bootstraps_current_account_without_caching(self):
        self.post(action="save", settings={"pageDisplay": 2})
        book = SimpleNamespace(id=1, title="Demo", series=[])
        library = SimpleNamespace(get_filtered_book=lambda key: book, order_authors=lambda books, flag: [])
        with patch.object(web, "calibre_db", library), patch.object(web, "_spread_archive", return_value=None), \
                patch.object(cps.config, "config_anonbrowse", 0, create=True), \
                patch.object(web, "config", SimpleNamespace(config_content_thumbs_enabled=False)), \
                patch.object(web.WorkerThread, "add"), patch.object(web, "N_", return_value="Reading"), \
                patch.object(web, "render_title_template", side_effect=lambda _, **kw: kw["reader_preferences"]):
            for fmt in ("cbz", "cbr", "cbt"):
                response = self.client.get("/read/1/" + fmt)
                self.assertTrue(response.cache_control.no_store)
                self.assertEqual(response.json, {"account": 1, "url": self.url, "settings": {"pageDisplay": 2}})
            self.assertEqual(self.client.get("/read/1/cbz", headers={"X-Account": "2"}).json["settings"], {})

    def test_collection_reread_uses_live_completion_without_erasing_bookmark(self):
        book = SimpleNamespace(id=1, title="Demo", series=[])
        library = SimpleNamespace(get_filtered_book=lambda key: book, order_authors=lambda books, flag: [])
        row = ub.ComicHistory(user_id=1, book_id=1, format="cbz", visit=1, sequence=1, page=12, total=12, finished=True)
        mark = ub.Bookmark(user_id=1, book_id=1, format="CBZ", bookmark_key="11")
        self.session.add_all([mark, row])
        self.session.commit()
        with patch.object(web, "calibre_db", library), patch.object(web, "_spread_archive", return_value=None), \
                patch.object(cps.config, "config_anonbrowse", 0, create=True), \
                patch.object(web, "config", SimpleNamespace(config_content_thumbs_enabled=False)), \
                patch.object(web.WorkerThread, "add"), patch.object(web, "N_", return_value="Reading"), \
                patch.object(web, "render_title_template", side_effect=lambda _, **kw: dict(
                    page=int(kw["bookmark"].bookmark_key) + 1 if kw["bookmark"] else 1)):
            url = "/read/1/cbz?source=collection"
            self.assertEqual(self.client.get(url).json["page"], 1)
            self.assertEqual(self.client.get("/read/1/cbz").json["page"], 12)
            row.finished, row.page, mark.bookmark_key = False, 4, "3"
            self.session.commit()
            self.assertEqual(self.client.get(url).json["page"], 4)
