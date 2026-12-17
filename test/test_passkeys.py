"""Isolated WebAuthn ceremonies with an ephemeral ES256 test authenticator."""
import json
import logging
import secrets
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fido2.cose import ES256
from fido2.utils import sha256, websafe_decode, websafe_encode
from fido2.webauthn import (AttestationObject, AttestedCredentialData,
                            AuthenticatorData, CollectedClientData)
from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from cps import ub


ORIGIN = "https://library.example.org"
FLAGS = AuthenticatorData.FLAG


class PasskeySetupTest(TestCase):
    def test_webauthn_runtime_dependency_declared(self):
        root = Path(__file__).resolve().parents[1]
        for filename in ("requirements.txt", "setup.cfg"):
            self.assertIn('fido2==2.2.1; python_version >= "3.10"', (root / filename).read_text())

    def test_dependency_check_is_optional_for_sites_without_passkeys(self):
        from cps import passkeys
        self.assertTrue(passkeys.available())
        with patch.dict(sys.modules, {"fido2": None}):
            self.assertFalse(passkeys.available())

    def test_chrome_virtual_authenticator(self):
        """Use real browser serialization, the production JS, and a disposable Flask client."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Browser checks require Playwright and Chrome")
        import test_pk_access as access_test

        access = access_test.AccessTest()
        self.addCleanup(access.doCleanups)
        access.setUp()
        access.login()
        script = Path(__file__).resolve().parents[1] / "cps" / "static" / "js" / "household-access.js"
        site = access_test.ORIGIN

        def route_request(route):
            request = route.request
            if request.url == site + "/":
                return route.fulfill(content_type="text/html", body=(
                    '<dialog id="pk-reauth"><form><button data-verify></button><button data-cancel></button>'
                    '<p role="status"></p></form></dialog>'
                    f'<script data-base="/access" data-csrf="{access.client.token}" src="/access.js"></script>'))
            if request.url == site + "/access.js":
                return route.fulfill(content_type="application/javascript", body=script.read_text())
            if request.url in (site + "/access/begin", site + "/access/finish"):
                result = access.client.post(request.url[len(site):], base_url=site, json=request.post_data_json,
                                            headers={"Origin": site, "X-CSRFToken": request.headers["x-csrftoken"]})
                return route.fulfill(status=result.status_code, json=result.json)
            return route.abort()

        with sync_playwright() as runner:
            browser = runner.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page()
            page.route("**/*", route_request)
            cdp = page.context.new_cdp_session(page)
            cdp.send("WebAuthn.enable")
            cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
                "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
                "hasUserVerification": True, "isUserVerified": True, "automaticPresenceSimulation": True}})
            page.goto(site)
            page.evaluate("householdAccess.passkey('register', {label:'Tablet'})")
            saved, = access.get().json["keys"]
            self.assertEqual(saved["label"], "Tablet")
            for index, params in enumerate(("{username:'Red',remember:true}", "{remember:true}")):
                access.get("/logout")
                access.client.token = access.get("/login").json["csrf"]
                if index:
                    # Also exercise the serialization fallback used on older WebKit.
                    page.add_init_script("""
                        delete PublicKeyCredential.parseRequestOptionsFromJSON;
                        delete PublicKeyCredential.prototype.toJSON;
                    """)
                page.reload()
                page.evaluate("householdAccess.passkey('login'," + params + ")")
                self.assertEqual(access.get().json["name"], "Red")
            self.assertIsNotNone(access.get().json["keys"][0]["last_used"])
            access.client.token = access.get("/").json["csrf"]
            page.reload()
            self.assertTrue(access.post("/pin", pin="0123").json["ok"])
            self.assertTrue(access.post("/lock").json["ok"])
            self.assertTrue(access.get("/access/status").json["locked"])
            page.evaluate("householdAccess.passkey('unlock')")
            self.assertFalse(access.get("/access/status").json["locked"])
            page.evaluate("householdAccess.passkey('reauth')")
            self.assertTrue(access.post("/keys", action="remove", id=saved["id"]).json["ok"])
            self.assertEqual(access.get().json["keys"], [])
            access.get("/logout")
            access.client.token = access.get("/login").json["csrf"]
            page.reload()
            result = page.evaluate("householdAccess.passkey('login').catch(error => error.name)")
            self.assertEqual(result, "invalid")
            self.assertEqual(access.get().status_code, 401)
            browser.close()


class TestAuthenticator:
    __test__ = False

    def __init__(self):
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.key = AttestedCredentialData.create(bytes(16), secrets.token_bytes(32),
                                                  ES256.from_cryptography_key(self.private.public_key()))

    def respond(self, options, counter=0, flags=FLAGS.UP | FLAGS.UV, cross_origin=False, origin=ORIGIN):
        registration = "user" in options
        client = CollectedClientData.create("webauthn.create" if registration else "webauthn.get",
                                            options["challenge"], origin, cross_origin=cross_origin)
        data = AuthenticatorData.create(sha256(b"library.example.org"), flags | FLAGS.AT if registration else flags,
                                        counter, self.key if registration else b"")
        response = {"clientDataJSON": websafe_encode(client)}
        if registration:
            self.handle = options["user"]["id"]
            response["attestationObject"] = websafe_encode(AttestationObject.create("none", data, {}))
        else:
            signature = self.private.sign(data + client.hash, ec.ECDSA(hashes.SHA256()))
            response.update(authenticatorData=websafe_encode(data), signature=websafe_encode(signature),
                            userHandle=self.handle)
        identifier = websafe_encode(self.key.credential_id)
        return dict(type="public-key", id=identifier, rawId=identifier, response=response)


class PasskeysTest(TestCase):
    def setUp(self):
        from cps import passkeys
        self.pk = passkeys
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "app.db"
        engine = create_engine("sqlite:///" + str(self.path))
        self.addCleanup(engine.dispose)
        for model in (ub.User, passkeys.Passkey, passkeys.PasskeyChallenge, passkeys.PasskeyPause):
            model.__table__.create(engine)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        replace = patch.object(ub, "session", self.db)
        replace.start()
        self.addCleanup(replace.stop)
        self.red = ub.User(id=1, name="Red", email="red@example.org", role=0)
        self.blue = ub.User(id=2, name="Blue", email="blue@example.org", role=0)
        self.db.add_all([self.red, self.blue])
        self.db.commit()
        self.app = Flask(__name__)
        self.app.secret_key = secrets.token_bytes(32)
        ctx = self.app.test_request_context("/", base_url=ORIGIN)
        ctx.push()
        self.addCleanup(ctx.pop)
        self.device = TestAuthenticator()

    def register(self, device=None, flags=FLAGS.UP | FLAGS.UV):
        options = self.pk.begin(self.red, "register", ORIGIN)
        self.assertEqual(options["authenticatorSelection"]["residentKey"], "required")
        self.assertEqual(options["authenticatorSelection"]["userVerification"], "required")
        self.assertEqual(options["rp"]["id"], "library.example.org")
        json.dumps(options)
        reply = (device or self.device).respond(options, flags=flags)
        self.assertEqual(self.pk.finish(self.red, "register", ORIGIN, reply, "Tablet"), 1)
        return options

    def test_discoverable_sign_in_and_multiple_credentials(self):
        one = self.register()
        two = self.register(TestAuthenticator())
        self.assertEqual(one["user"]["id"], two["user"]["id"])
        self.assertEqual(len(websafe_decode(one["user"]["id"])), 32)
        self.assertEqual(two["excludeCredentials"][0]["id"], websafe_encode(self.device.key.credential_id))
        for user, purpose in [(None, "login"), (self.red, "login"), (self.red, "unlock"), (self.red, "reauth")]:
            options = self.pk.begin(user, purpose, ORIGIN)
            self.assertEqual(options["userVerification"], "required")
            self.assertEqual(options["rpId"], "library.example.org")
            self.assertEqual(len(options.get("allowCredentials", [])), 2 if user else 0)
            self.assertEqual(self.pk.finish(user, purpose, ORIGIN, self.device.respond(options)), 1)
        self.assertTrue(any(k["last_used"] for k in self.pk.list_keys(1)))
        self.assertEqual(self.db.query(self.pk.PasskeyChallenge).count(), 0)

    def test_register_locally_then_sign_in_across_devices(self):
        options = self.pk.begin(self.red, "register", ORIGIN)
        response = self.device.respond(options)
        response["authenticatorAttachment"] = "cross-platform"
        with self.assertRaises(self.pk.PasskeyError):
            self.pk.finish(self.red, "register", ORIGIN, response)
        self.register()
        assertion = self.device.respond(self.pk.begin(None, "login", ORIGIN))
        assertion["authenticatorAttachment"] = "cross-platform"
        self.assertEqual(self.pk.finish(None, "login", ORIGIN, assertion), 1)

    def test_pause_keeps_every_key_but_blocks_all_ceremonies(self):
        self.register()
        other = TestAuthenticator()
        self.register(other)
        keys = self.pk.list_keys(1)
        assertion = self.device.respond(self.pk.begin(None, "login", ORIGIN))
        self.pk.set_enabled(1, False)
        self.assertTrue(self.pk.paused(1))
        self.assertFalse(self.pk.paused(2))
        with self.assertRaises(self.pk.PasskeyError):
            self.pk.finish(None, "login", ORIGIN, assertion)
        for purpose in ("register", "login", "reauth", "unlock"):
            with self.assertRaises(self.pk.PasskeyError):
                self.pk.begin(self.red, purpose, ORIGIN)
        reply = other.respond(self.pk.begin(None, "login", ORIGIN))
        with self.assertRaises(self.pk.PasskeyError):
            self.pk.finish(None, "login", ORIGIN, reply)
        self.assertEqual(self.pk.list_keys(1), keys)
        self.pk.set_enabled(1, True)
        for device in (self.device, other):
            reply = device.respond(self.pk.begin(None, "login", ORIGIN))
            self.assertEqual(self.pk.finish(None, "login", ORIGIN, reply), 1)

    def test_pause_cancels_pending_registration_and_last_removal_resets_mode(self):
        self.register()
        reply = TestAuthenticator().respond(self.pk.begin(self.red, "register", ORIGIN))
        self.pk.set_enabled(1, False)
        with self.assertRaises(self.pk.PasskeyError):
            self.pk.finish(self.red, "register", ORIGIN, reply)
        key, = self.pk.list_keys(1)
        self.pk.remove(1, key["id"])
        self.assertFalse(self.pk.paused(1))
        with self.assertRaises(self.pk.PasskeyError):
            self.pk.set_enabled(1, True)
        self.register()

    def test_scoped_management(self):
        self.register()
        self.assertEqual(self.pk.list_keys(2), [])
        row, = self.pk.list_keys(1)
        self.assertEqual(set(row), {"id", "label", "created", "last_used"})
        for method, args in ((self.pk.rename, ["New name"]), (self.pk.remove, [])):
            with self.assertRaises(self.pk.PasskeyError):
                method(2, row["id"], *args)
        self.pk.rename(1, row["id"], "  Phone  ")
        self.assertEqual(self.pk.list_keys(1)[0]["label"], "Phone")
        self.pk.remove(1, row["id"])
        self.assertEqual(self.pk.list_keys(1), [])

    def test_session_purpose_account_and_expiry(self):
        self.register()
        for user, purpose in [(self.red, "reauth"), (self.blue, "login"), (None, "login")]:
            reply = self.device.respond(self.pk.begin(self.red, "login", ORIGIN))
            with self.assertRaises(self.pk.PasskeyError):
                self.pk.finish(user, purpose, ORIGIN, reply)
        reply = self.device.respond(self.pk.begin(self.red, "login", ORIGIN))
        with self.app.test_request_context("/", base_url=ORIGIN), self.assertRaises(self.pk.PasskeyError):
            self.pk.finish(self.red, "login", ORIGIN, reply)
        self.assertEqual(self.pk.finish(self.red, "login", ORIGIN, reply), 1)
        with self.assertRaises(self.pk.PasskeyError):
            self.pk.finish(self.red, "login", ORIGIN, reply)
        with patch.object(self.pk.time, "time", return_value=1000):
            reply = self.device.respond(self.pk.begin(None, "login", ORIGIN))
        with self.assertRaises(self.pk.PasskeyError):
            self.pk.finish(None, "login", ORIGIN, reply)
        self.pk.prune(self.path)
        self.assertEqual(self.db.query(self.pk.PasskeyChallenge).count(), 0)

    def test_required_checks(self):
        with self.assertRaises(self.pk.PasskeyError):
            self.register(flags=FLAGS.UP)
        self.register()
        with self.assertRaises(self.pk.PasskeyError):
            self.register()
        for kwargs in [dict(flags=FLAGS.UP), dict(cross_origin=True), dict(origin="https://other.example.org")]:
            reply = self.device.respond(self.pk.begin(None, "login", ORIGIN), **kwargs)
            with self.assertRaises(self.pk.PasskeyError):
                self.pk.finish(None, "login", ORIGIN, reply)
        for field, value in [("userHandle", None), ("userHandle", "YQ"), ("signature", "YQ")]:
            reply = self.device.respond(self.pk.begin(None, "login", ORIGIN))
            reply["response"][field] = value
            with self.assertRaises(self.pk.PasskeyError):
                self.pk.finish(None, "login", ORIGIN, reply)

    def test_normal_log_never_records_credential_identifiers(self):
        self.assertFalse(logging.getLogger("fido2.server").isEnabledFor(logging.INFO))

    def test_incomplete_browser_response_and_invalid_label(self):
        for credential in [None, {}, {"type": "public-key", "rawId": "YQ", "response": {}}]:
            self.pk.begin(self.red, "register", ORIGIN)
            with self.assertRaises(self.pk.PasskeyError):
                self.pk.finish(self.red, "register", ORIGIN, credential)
        for label in [False, [], " " * 5, "a" * 65]:
            reply = self.device.respond(self.pk.begin(self.red, "register", ORIGIN))
            with self.assertRaises(self.pk.PasskeyError):
                self.pk.finish(self.red, "register", ORIGIN, reply, label)
        self.assertEqual(self.pk.list_keys(1), [])

    def test_prune_only_expired_challenges(self):
        with patch.object(self.pk.time, "time", return_value=1000):
            self.pk.begin(None, "login", ORIGIN)
        with self.app.test_request_context("/", base_url=ORIGIN):
            self.pk.begin(None, "login", ORIGIN)
        self.assertEqual(self.db.query(self.pk.PasskeyChallenge).count(), 2)
        self.pk.prune(self.path)
        self.assertEqual(self.db.query(self.pk.PasskeyChallenge).count(), 1)

    def test_synced_passkeys_and_counter_policy(self):
        flags = FLAGS.UP | FLAGS.UV | FLAGS.BE
        self.register(flags=flags)
        for count in [0, 0, 1, 2]:
            options = self.pk.begin(None, "login", ORIGIN)
            reply = self.device.respond(options, counter=count, flags=flags | FLAGS.BS)
            self.assertEqual(self.pk.finish(None, "login", ORIGIN, reply), 1)
        reply = self.device.respond(self.pk.begin(None, "login", ORIGIN), counter=1, flags=flags)
        with self.assertRaises(self.pk.PasskeyError):
            self.pk.finish(None, "login", ORIGIN, reply)
