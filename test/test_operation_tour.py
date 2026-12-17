"""Isolated account migration and per-device tour completion."""
import secrets
from tempfile import NamedTemporaryFile
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect, generate_csrf
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import constants, ub, web


class OperationTourTest(TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        self.db = Session(self.engine)
        self.addCleanup(self.db.close)
        session = patch.object(ub, "session", self.db)
        session.start()
        self.addCleanup(session.stop)

    def test_migration_preserves_existing_accounts_and_partial_completion(self):
        with self.engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE user (id INTEGER PRIMARY KEY, name TEXT, email TEXT, role INTEGER, "
                "password TEXT, kindle_mail TEXT, locale TEXT, sidebar_view INTEGER, default_language TEXT, "
                "denied_tags TEXT, allowed_tags TEXT, preferred_tags TEXT, denied_column_value TEXT, "
                "allowed_column_value TEXT, view_settings JSON, kobo_only_shelves_sync INTEGER)"))
            conn.execute(text("INSERT INTO user (id, name, role) VALUES (1, 'Existing', 0)"))
        ub.Base.metadata.create_all(self.engine)
        self.db.add(ub.Registration(domain="%.%", allow=1))
        self.db.commit()
        ub.migrate_Database(self.db)
        old = self.db.query(ub.User).filter_by(name="Existing").one()
        self.assertEqual(old.tour_seen, 15)
        for key in ub.TOUR_BITS:
            self.assertEqual(old.tour_pending(*key), key[0] == "advanced" or key[1] == "tablet")
        new = ub.User(name="New", email="new@example.org")
        self.db.add(new)
        self.db.commit()
        self.assertEqual(new.tour_seen, 0)
        self.assertTrue(all(new.tour_pending(*key) for key in ub.TOUR_BITS))
        new.tour_seen = 2
        self.db.commit()
        ub.migrate_Database(self.db)
        self.db.expire_all()
        self.assertEqual(new.tour_seen, 2)
        self.assertEqual(old.tour_seen, 15)

    def test_authenticated_current_account_only_and_atomic_merge(self):
        ub.User.__table__.create(self.engine)
        for uid in (1, 2, 3):
            self.db.add(ub.User(id=uid, name=str(uid), email=str(uid) + "@example.org",
                                role=constants.ROLE_ANONYMOUS if uid == 3 else 0))
        self.db.commit()
        app = Flask(__name__)
        app.testing = True
        app.secret_key = secrets.token_bytes(32)
        CSRFProtect(app)
        login = LoginManager(app)
        login.user_loader(lambda uid: self.db.query(ub.User).filter_by(id=int(uid)).one())
        app.add_url_rule("/token", view_func=generate_csrf)
        url = "/ajax/operation-tour"
        app.add_url_rule(url, view_func=web.complete_tour, methods=["POST"])
        client = app.test_client()
        headers = {"X-CSRFToken": client.get("/token").get_data(as_text=True)}
        body = {"kind": "home", "device": "touch"}
        self.assertEqual(client.post(url, json=body, headers=headers).status_code, 401)
        with client.session_transaction() as session:
            session["_user_id"] = "3"
        self.assertEqual(client.post(url, json=body, headers=headers).status_code, 403)
        with client.session_transaction() as session:
            session["_user_id"] = "1"
        self.assertEqual(client.post(url, json=body).status_code, 400)
        for bad in ([], {}, dict(body, user_id=2), dict(body, kind="invalid"), dict(body, device=[])):
            self.assertEqual(client.post(url, json=bad, headers=headers).status_code, 400)
        account = self.db.query(ub.User).filter_by(id=1).one()
        self.assertTrue(account.tour_pending("reader", "desktop"))
        # Another device completed a different tour after this user object was loaded.
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE user SET tour_seen = 8 WHERE id = 1"))
        for _ in range(2):
            self.assertEqual(client.post(url, json=body, headers=headers).json, {"ok": True})
        self.assertFalse(account.tour_pending("reader", "desktop"))
        self.assertFalse(account.tour_pending("home", "touch"))
        self.assertTrue(account.tour_pending("home", "desktop"))
        self.assertTrue(account.tour_pending("reader", "touch"))
        self.assertEqual([row[0] for row in self.db.query(ub.User.tour_seen).order_by(ub.User.id)], [9, 0, 0])
        for device, expected in (("touch", 25), ("touch", 25), ("desktop", 57)):
            payload = {"kind": "advanced", "device": device}
            self.assertEqual(client.post(url, json=payload, headers=headers).json, {"ok": True})
            self.assertFalse(account.tour_pending("advanced", "touch"))
            self.assertEqual(account.tour_pending("advanced", "desktop"), device == "touch")
            self.assertEqual([row[0] for row in self.db.query(ub.User.tour_seen).order_by(ub.User.id)],
                             [expected, 0, 0])
        for kind in ("home", "advanced", "reader"):
            self.assertTrue(account.tour_pending(kind, "tablet"))
            tablet = {"kind": kind, "device": "tablet"}
            for _ in range(2):
                self.assertEqual(client.post(url, json=tablet, headers=headers).json, {"ok": True})
            self.assertFalse(account.tour_pending(kind, "tablet"))
        self.assertTrue(account.tour_pending("reader", "touch"))
        self.assertTrue(account.tour_pending("home", "desktop"))
        self.assertEqual([row[0] for row in self.db.query(ub.User.tour_seen).order_by(ub.User.id)], [505, 0, 0])
