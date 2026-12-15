"""Isolated app database and authenticated requests for comic spread preferences."""
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from sqlalchemy import create_engine
from sqlalchemy.orm import scoped_session, sessionmaker

import cps
from cps import ub

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import web


@contextmanager
def attach_spread_store(app, root, book):
    """Attach the actual route to a test app, with no access to production app.db."""
    app.secret_key = os.urandom(32)
    login = LoginManager(app)

    @login.request_loader
    def load_user(req):
        user_id = int(req.headers.get("X-Test-User", "1"))
        if user_id == 0:
            return None
        return SimpleNamespace(id=user_id, is_authenticated=True, is_anonymous=user_id == 3,
                               role_viewer=lambda: user_id != 4)

    app.add_url_rule("/ajax/reader_spread/<int:book_id>/<book_format>", "web.set_reader_spread",
                     web.set_reader_spread, methods=["POST"])
    engine = create_engine("sqlite:///{}".format(root / "spreads.db"))
    ub.ComicSpread.__table__.create(engine, checkfirst=True)
    session = scoped_session(sessionmaker(bind=engine))
    app.teardown_appcontext(lambda exc: session.remove())
    db = SimpleNamespace(get_filtered_book=lambda book_id: book if book_id == book.id else None)
    config = SimpleNamespace(config_calibre_dir=str(root))
    try:
        with patch.object(web, "calibre_db", db), patch.object(web, "config", config), \
                patch.object(ub, "session", session):
            yield lambda fmt="cbz": web._reader_spread_config(book, fmt)
    finally:
        session.remove()
        engine.dispose()


class SpreadStorageTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.archive = root / "sample.cbz"
        self.archive.write_bytes(b"no archive parsing required")
        (root / "sample.cbr").write_bytes(b"another format")
        self.book = SimpleNamespace(id=14, path="", uuid="sample",
                                    data=[SimpleNamespace(format=fmt, name="sample") for fmt in ("CBZ", "CBR")])
        self.app = Flask(__name__)
        store = attach_spread_store(self.app, root, self.book)
        self.config = store.__enter__()
        self.addCleanup(store.__exit__, None, None, None)
        self.client = self.app.test_client()
        self.rule = {"first": 2, "cuts": [35, 62]}

    def read(self, user=1, fmt="cbz"):
        with self.app.test_request_context(headers={"X-Test-User": str(user)}):
            return self.config(fmt)

    def post(self, cfg, rule, user=1):
        return self.client.post(cfg["url"], json={"revision": cfg["revision"], "rule": rule},
                                headers={"X-Test-User": str(user)})

    def test_account_format_and_archive_isolation(self):
        cfg = self.read()
        self.assertIsNone(cfg["rule"])
        cfg["url"] = cfg["url"].replace("cbz", "CBZ")
        result = self.post(cfg, self.rule)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.read()["rule"], self.rule)
        self.assertEqual(self.read()["revision"], result.json["revision"])
        self.assertIsNone(self.read(user=2)["rule"])
        self.assertIsNone(self.read(fmt="cbr")["rule"])
        self.archive.write_bytes(b"replacement")
        self.assertIsNone(self.read()["rule"])
        self.assertEqual(self.post(dict(result.json, url=cfg["url"]), None).status_code, 409)
        self.assertEqual(self.post(self.read(), self.rule).status_code, 200)
        self.book.uuid = "another-library"
        self.assertIsNone(self.read()["rule"])

    def test_concurrent_tab_conflict_and_reset(self):
        cfg = self.read()
        self.assertEqual(self.post(cfg, self.rule).status_code, 200)
        self.assertEqual(self.post(cfg, None).status_code, 409)
        latest = self.read()
        self.assertEqual(self.post(latest, None).status_code, 200)
        self.assertEqual(self.post(latest, self.rule).status_code, 409)
        self.assertIsNone(self.read()["rule"])

    def test_open_is_read_only_and_missing_file_disables_sync(self):
        cfg = self.read()
        self.assertEqual(ub.session.query(ub.ComicSpread).count(), 0)
        self.book.path = "no-file-here"
        self.assertIsNone(self.read())
        self.assertEqual(self.post(cfg, self.rule).status_code, 404)
        self.assertEqual(ub.session.query(ub.ComicSpread).count(), 0)

    def test_recheck_access_format_and_visibility(self):
        cfg = self.read()
        self.assertIsNone(self.read(user=0))
        self.assertIsNone(self.read(user=3))
        self.assertEqual(self.post(cfg, self.rule, user=0).status_code, 401)
        self.assertEqual(self.post(cfg, self.rule, user=3).status_code, 404)
        self.assertEqual(self.post(cfg, self.rule, user=4).status_code, 403)
        self.assertEqual(self.post(dict(cfg, url=cfg["url"].replace("cbz", "pdf")), None).status_code, 404)
        self.book.id = 15
        self.assertEqual(self.post(cfg, self.rule).status_code, 404)

    def test_malformed_rules_are_not_saved(self):
        cfg = self.read()
        for cuts in ([1], [False], [4.3], [6, 4], [6, 6], [2 ** 35], list(range(2, 515)), {}, None):
            with self.subTest(cuts=cuts):
                self.assertEqual(self.post(cfg, {"first": 1, "cuts": cuts}).status_code, 400)
        for first in (False, True, 0, 3, 1.5, None):
            self.assertEqual(self.post(cfg, {"first": first, "cuts": []}).status_code, 400)
        for body in ([], {}, {"rule": None}, {"revision": cfg["revision"]}):
            self.assertEqual(self.client.post(cfg["url"], json=body).status_code, 400)
        self.assertEqual(self.read(), cfg)

    @skipUnless(cps.csrf, "Flask-WTF is optional")
    def test_csrf_enforced(self):
        from flask_wtf.csrf import CSRFProtect, generate_csrf
        CSRFProtect(self.app)
        self.app.add_url_rule("/token", view_func=lambda: generate_csrf())
        cfg = self.read()
        self.assertEqual(self.post(cfg, self.rule).status_code, 400)
        token = self.client.get("/token").get_data(as_text=True)
        response = self.client.post(cfg["url"], json={"revision": cfg["revision"], "rule": self.rule},
                                    headers={"X-CSRFToken": token})
        self.assertEqual(response.status_code, 200)
