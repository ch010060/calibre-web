"""Household account lifecycle using isolated SQLite fixtures."""
from unittest import TestCase

from flask import Flask, request
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from cps import ub


class AccessCleanupTest(TestCase):
    tables = ("user_session", "device_login", "access_device", "access_pin", "passkey_challenge", "passkey",
              "passkey_pause", "access_pin_grant", "access_pin_delay")

    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        ub.User.__table__.create(engine)
        db = self.db = Session(engine)
        self.addCleanup(db.close)
        db.add_all([ub.User(id=1, name="Blue", email="b@example.org", password="old"),
                    ub.User(id=2, name="Red", email="r@example.org", password="old")])
        for table in self.tables:
            db.execute(text(f"CREATE TABLE {table}(user_id INTEGER)"))
            db.execute(text(f"INSERT INTO {table} VALUES (1), (2)"))
        db.commit()

    def check_owners(self, *, keep_keys):
        for table in self.tables:
            expected = [1, 2] if keep_keys and table in ("passkey", "passkey_pause") else [2]
            self.assertEqual([row[0] for row in self.db.execute(text(f"SELECT user_id FROM {table} ORDER BY 1"))],
                             expected, table)

    def test_change_password_revokes_access_without_removing_passkeys(self):
        self.db.query(ub.User).filter_by(id=1).one().password = "new"
        self.db.commit()
        self.check_owners(keep_keys=True)

    def test_removal_clears_credentials_before_account_id_reuse(self):
        ub.revoke_access(self.db.connection(), 1, remove_keys=True)
        self.check_owners(keep_keys=False)
        self.db.rollback()
        for table in self.tables:
            self.assertEqual(self.db.execute(text(f"SELECT count(*) FROM {table}")).scalar(), 2)


class VerificationPolicyTest(TestCase):
    def test_check_only_sensitive_mutations(self):
        from cps.reauth_policy import needs_verification

        app = Flask(__name__)
        for endpoint in ("admin.edit_user", "web.profile", "admin.reset_user_password", "admin.snapshots_api"):
            app.add_url_rule("/" + endpoint, endpoint, lambda: "", methods=["GET", "POST"])

        def check(endpoint, expected, method="POST", **kwargs):
            with app.test_request_context("/" + endpoint, method=method, **kwargs):
                self.assertIs(needs_verification(request), expected)

        for route in ("admin.edit_user", "web.profile"):
            check(route, True, data={"password": "new"})
            # An admin edit recalculates all roles even when no boxes are checked.
            check(route, route == "admin.edit_user", data={"password": "", "locale": "en"})
        check("admin.reset_user_password", True)
        check("admin.snapshots_api", True, json={"action": "restore"})
        for action in ("preview", "pin"):
            check("admin.snapshots_api", False, json={"action": action})
        check("admin.snapshots_api", False, json=[])
        check("admin.snapshots_api", False, method="GET")
