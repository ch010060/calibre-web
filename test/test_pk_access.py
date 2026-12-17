"""Integration tests with independent browser clients and a disposable app.db."""
from unittest import TestCase
from unittest.mock import patch

import test_household as fixture


ORIGIN = "https://books.example.org"
BASE = "/access"


class AccessTest(TestCase):
    def setUp(self):
        self.fx = fixture.HouseholdTest()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.app = self.fx.app
        self.app.config.update(PASSKEY_ORIGIN=ORIGIN, WTF_CSRF_SSL_STRICT=False)
        self.app.session_interface = fixture.cps.SiteSessions()
        from cps import access
        self.access = access
        for table in fixture.ub.Base.metadata.sorted_tables:
            if table.name.startswith(("access_", "passkey")):
                table.create(self.fx.engine, checkfirst=True)
        cfg = patch.object(access, "config", self.fx.config)
        cfg.start()
        self.addCleanup(cfg.stop)
        self.app.register_blueprint(access.bp)
        self.client = self.fx.client
        self.app.add_url_rule("/book/1", "web.book", lambda: "book")
        self.app.add_url_rule("/page", "web.page", lambda: "image")
        self.app.add_url_rule("/profile", "web.profile", lambda: "saved", methods=["POST"])

    def get(self, path=BASE, client=None):
        return (client or self.client).get(path, base_url=ORIGIN)

    def login(self, name="Red", remember=True, client=None):
        client = client or self.client
        token = self.get("/login", client).json["csrf"]
        data = dict(username=name, password=self.fx.password, csrf_token=token)
        if remember:
            data["remember_me"] = "on"
        response = client.post("/login", data=data, base_url=ORIGIN)
        self.assertEqual(response.status_code, 302)
        client.token = self.get("/", client).json["csrf"]
        return response

    def post(self, path, client=None, **data):
        client = client or self.client
        return client.post(BASE + path, base_url=ORIGIN, json=data,
                           headers={"X-CSRFToken": client.token, "Origin": ORIGIN})

    def test_transport_and_origin(self):
        response = self.login()
        cookie = next(v for v in response.headers.getlist("Set-Cookie") if v.startswith("__Host-"))
        self.assertIn("__Host-", cookie)
        self.assertIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertEqual(self.client.get(BASE).status_code, 404)
        self.assertEqual(self.client.get("/", base_url="http://books.example.org").json["uid"], 0)
        self.assertEqual(self.client.post(BASE + "/begin", base_url=ORIGIN, json={"purpose":"register"},
                         headers={"X-CSRFToken": self.client.token, "Origin":"https://other.example.org"}).status_code, 403)
        self.assertEqual(self.client.post(BASE + "/lock", base_url=ORIGIN, json={}).status_code, 400)
        self.assertEqual(self.get().json["name"], "Red")
        self.assertTrue(self.get().json["recent"])
        self.assertEqual(self.get().json["keys"], [])

    def test_webauthn_start(self):
        self.client.token = self.get("/login").json["csrf"]
        self.assertEqual(self.post("/begin", purpose="login").json["rpId"], "books.example.org")
        self.assertEqual(self.post("/begin", purpose="register").status_code, 401)
        self.login()
        options = self.post("/begin", purpose="register").json
        self.assertEqual(options["rp"]["id"], "books.example.org")
        self.assertEqual(options["authenticatorSelection"]["userVerification"], "required")
        self.assertEqual(options["authenticatorSelection"]["authenticatorAttachment"], "platform")
        self.assertEqual(self.post("/finish", purpose="register", credential={}).status_code, 400)

    def test_runtime_required_only_on_configured_sites(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder, patch.object(self.access.passkeys, "available", return_value=False):
            path = Path(folder) / "app.db"
            self.access.configure(self.app, path)
            path.with_name(".household-origin").write_text(ORIGIN)
            with self.assertRaisesRegex(RuntimeError, "fido2"):
                self.access.configure(self.app, path)

    def test_legacy_cookie_name_without_flask2(self):
        from flask.sessions import SecureCookieSessionInterface
        from flask import request
        legacy = fixture.cps.StaticNoSessionInterface()
        with self.app.test_request_context("/"), \
                patch.object(SecureCookieSessionInterface, "open_session", return_value={}), \
                patch.object(SecureCookieSessionInterface, "get_cookie_name", None, create=True):
            self.assertEqual(legacy.open_session(self.app, request), {})

    def test_secure_origin_needs_cookie_name_support(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from flask.sessions import SecureCookieSessionInterface
        with TemporaryDirectory() as folder, \
                patch.object(SecureCookieSessionInterface, "get_cookie_name", None, create=True):
            path = Path(folder) / "app.db"
            self.access.configure(self.app, path)
            path.with_name(".household-origin").write_text(ORIGIN)
            with self.assertRaisesRegex(RuntimeError, "Flask"):
                self.access.configure(self.app, path)

    def test_mode_requires_full_verification_and_an_existing_key(self):
        self.login()
        self.assertFalse(self.get().json["paused"])
        for value in ("false", 1, None, False, True):
            self.assertEqual(self.post("/passkey-mode", enabled=value).status_code, 400)
        self.post("/pin", pin="0001")
        self.post("/lock")
        self.assertEqual(self.post("/passkey-mode", enabled=True).status_code, 423)
        self.post("/unlock", pin="0001")
        self.assertEqual(self.post("/passkey-mode", enabled=True).status_code, 403)

    def test_lock_unlock(self):
        self.login()
        for value in ("123", "12345", "１２３４", "111 ", 1234, False):
            self.assertEqual(self.post("/pin", pin=value).status_code, 400)
        self.assertTrue(self.post("/pin", pin="0123").json["ok"])
        self.assertTrue(self.post("/lock").json["ok"])
        self.assertEqual(self.get("/page").status_code, 423)
        self.assertEqual(self.get("/book/1").status_code, 302)
        self.assertEqual(self.get().status_code, 423)
        self.assertEqual(self.post("/activity").status_code, 423)
        self.assertTrue(self.get(BASE + "/status").json["locked"])
        self.assertEqual(self.post("/unlock", pin="123").status_code, 400)
        self.assertTrue(self.post("/unlock", pin="0123").json["ok"])
        self.assertFalse(self.get().json["recent"])
        self.assertEqual(self.post("/pin", pin=None).json["error"], "reauth_required")
        self.assertEqual(self.get("/book/1").data, b"book")
        self.assertTrue(self.post("/password", password=self.fx.password).json["ok"])
        self.assertTrue(self.post("/pin", pin=None).json["ok"])
        self.assertFalse(self.get().json["pin"])

    def test_five_failures_require_full_verification(self):
        self.login()
        self.post("/pin", pin="0012")
        self.post("/lock")
        with patch.object(self.access, "_now", return_value=int(fixture.time.time())) as clock:
            for i in range(5):
                result = self.post("/unlock", pin="3456").json
                self.assertEqual(result["error"], "bad_pin" if i < 4 else "pin_blocked")
                clock.return_value += result.get("retry_after", 0)
        self.assertEqual(self.post("/unlock", pin="0012").json["error"], "pin_blocked")
        self.assertTrue(self.post("/password", password=self.fx.password).json["ok"])
        self.assertTrue(self.get().json["recent"])
        self.assertFalse(self.get(BASE + "/status").json["locked"])

    def test_revocation_and_idle(self):
        self.login()
        peer = self.app.test_client()
        self.login(client=peer)
        other = self.app.test_client()
        self.login("Blue", client=other)
        self.post("/pin", pin="9876")
        self.assertFalse(self.get(client=other).json["pin"])
        self.assertTrue(self.get(client=peer).json["pin"])
        self.assertTrue(self.post("/minutes", minutes=5).json["ok"])
        self.assertEqual(self.get(client=peer).json["minutes"], 0)
        self.assertEqual(len(self.get().json["devices"]), 2)
        self.assertTrue(self.post("/devices", id="others").json["ok"])
        self.assertEqual(self.get(client=peer).status_code, 401)
        self.assertEqual(self.get(client=other).json["name"], "Blue")
        with patch.object(self.access, "_now", return_value=int(fixture.time.time())+301):
            self.assertTrue(self.get(BASE+"/status").json["locked"])
            self.assertEqual(self.get("/page").status_code, 423)

    def test_temporary_login_cannot_use_pin(self):
        self.login(remember=False)
        self.assertFalse(self.get().json["remembered"])
        self.assertEqual(self.post("/lock").status_code, 403)
        self.assertEqual(self.post("/unlock", pin="1111").status_code, 403)
