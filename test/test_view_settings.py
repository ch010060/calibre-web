"""Legacy preference writes with stale ORM objects from independent devices."""
from itertools import permutations
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from sqlalchemy import create_engine, exc
from sqlalchemy.orm import sessionmaker

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import admin, constants, search_metadata, ub, usermanagement, web


class ViewSettingsTest(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        ub.Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, expire_on_commit=False)
        with self.Session() as session:
            for uid, role in enumerate((constants.ROLE_ADMIN, constants.ROLE_VIEWER, constants.ROLE_ANONYMOUS), 1):
                session.add(ub.User(id=uid, name=str(uid), email=f"{uid}@example.invalid", role=role))
            session.commit()
        app = Flask(__name__)
        app.testing = True
        app.secret_key = "synthetic"
        login = LoginManager(app)
        login.request_loader(lambda req: self.account)
        for path, handler in (("view", web.update_view), ("table", web.update_table_settings),
                              ("useredit", admin.update_table_settings),
                              ("metadata", search_metadata.metadata_change_active_provider)):
            app.add_url_rule("/" + path, path, handler, methods=["POST"])
        app.add_url_rule("/continuous", "continuous", web.library_continuous, methods=["GET", "POST"])
        self.client = app.test_client()
        self._patch(usermanagement, "config", SimpleNamespace(config_anonbrowse=1))
        self._patch(search_metadata, "cl", [SimpleNamespace(__id__="google")])

    def _patch(self, module, name, value):
        change = patch.object(module, name, value)
        change.start()
        self.addCleanup(change.stop)

    def test_device_order_does_not_matter(self):
        edits = [("table", {"title": "false"}), ("table", {"authors": "true"}),
                 ("continuous?account=1", {"enabled": False}),
                 ("view", {"series": {"dir": "desc", "series_view": "grid"}})]
        for order in permutations(edits):
            with self.subTest(order=order), self.Session() as db:
                db.get(ub.User, 1).view_settings = {}
                db.commit()
                devices = [self.Session() for _ in edits]
                accounts = [device.get(ub.User, 1) for device in devices]
                # Another device saves after all three have read the old settings.
                newer = {"comic_reader": {"prefetch": 20}, "language_badges": ["ja"],
                         "personal_home": {"sizes": {"tablet": 180}}, "series": {"stored": "new"}}
                db.get(ub.User, 1).view_settings = newer
                db.commit()
                for device, self.account, (path, body) in zip(devices, accounts, order):
                    with device, patch.object(ub, "session", device):
                        self.assertEqual(self.client.post("/" + path, json=body).status_code, 200)
                        self.assertEqual(self.account.view_settings["comic_reader"], newer["comic_reader"])
                db.expire_all()
                self.assertEqual(db.get(ub.User, 1).view_settings, {
                    **newer, "table": {"title": "false", "authors": "true"}, "library": {"continuous": False},
                    "series": {"stored": "new", "dir": "desc", "series_view": "grid"}})
                self.assertEqual(db.get(ub.User, 2).view_settings, {})

    def test_continuous_scope_default_and_validation(self):
        with self.Session() as db, patch.object(ub, "session", db):
            self.account = db.get(ub.User, 2)
            url = "/continuous?account=2"
            self.assertTrue(self.client.get(url).json["enabled"])
            for body in (None, {}, {"enabled": None}, {"enabled": 1}, {"enabled": "false"}):
                self.assertEqual(self.client.post(url, json=body).status_code, 400)
            self.assertEqual(self.client.post("/continuous?account=1", json={"enabled": False}).status_code, 409)
            self.assertEqual(self.account.view_settings, {})
            for value in (False, True):
                self.assertEqual(self.client.post(url, json={"enabled": value}).json["enabled"], value)
                response = self.client.get(url)
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assertEqual(response.json["enabled"], value)

    def test_sort_metadata_and_admin_preserve_siblings(self):
        with self.Session() as db, patch.object(ub, "session", db):
            self.account = db.get(ub.User, 1)
            self.account.view_settings = {"metadata": {"amazon": True}, "useredit": {"name": "true"},
                                          "author": {"dir": "asc"}}
            db.commit()
            self.assertEqual(self.client.post("/metadata", json={"id": "google", "value": False}).status_code, 200)
            self.assertEqual(self.client.post("/useredit", json={"admin_role": "false"}).status_code, 200)
            for order in ("old", "new"):
                self.account.set_view_property("author", "stored", order)
            self.assertEqual(self.account.view_settings, {"metadata": {"amazon": True, "google": False},
                                                         "useredit": {"name": "true", "admin_role": "false"},
                                                         "author": {"dir": "asc", "stored": "new"}})

    def test_invalid_patch_cannot_delete_or_replace_siblings(self):
        with self.Session() as db, patch.object(ub, "session", db):
            self.account = db.get(ub.User, 2)
            self.assertEqual(self.client.post("/useredit", json={"name": "true"}).status_code, 403)
            for path, body in (("view", {"author": {"dir": "asc"}, "comic_reader": {"theme": None}}),
                               ("view", {"series": {"stored": "old"}}), ("table", {"title": None}),
                               ("table", []), ("metadata", {"id": "google", "value": None})):
                self.assertEqual(self.client.post("/" + path, json=body).status_code, 400)
            self.assertEqual(self.account.view_settings, {})

    def test_null_settings_and_failed_commit(self):
        with self.Session() as db, patch.object(ub, "session", db):
            self.account = db.get(ub.User, 1)
            self.account.view_settings = None
            db.commit()
            self.assertIsNone(self.account.get_view_property("series", "dir"))
            self.assertEqual(self.client.post("/table", json={"authors": "true"}).status_code, 200)
            with patch.object(db, "commit", side_effect=exc.OperationalError("busy", {}, None)), \
                    patch.object(ub.log, "error_or_exception"):
                self.assertEqual(self.client.post("/table", json={"authors": "false"}).status_code, 503)
            self.assertEqual(self.account.view_settings, {"table": {"authors": "true"}})

    def test_anonymous_preferences_stay_in_browser_session(self):
        with self.Session() as db, patch.object(ub, "session", db):
            self.account = ub.Anonymous()
            for direction in ("asc", "desc"):
                self.assertEqual(self.client.post("/view", json={"author": {"dir": direction}}).status_code, 200)
            with self.client.session_transaction() as browser:
                self.assertEqual(browser["view"]["author"]["dir"], "desc")
            self.assertEqual(db.get(ub.User, 3).view_settings, {})
