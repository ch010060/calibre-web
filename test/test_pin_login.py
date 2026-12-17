"""A PIN is only useful with an enrolled browser on an allowed network."""
import time
from unittest import TestCase
from unittest.mock import patch

import test_pk_access as fixture
from test_household import constants, ub

LAN = "192.168.1.22"
VPN = "192.168.100.14"
NETWORKS = ["192.168.1.0/24", "192.168.100.0/24"]


class BrowserPIN(TestCase):
    get = fixture.AccessTest.get
    post = fixture.AccessTest.post
    login = fixture.AccessTest.login

    def setUp(self):
        fixture.AccessTest.setUp(self)
        self.client.environ_base["REMOTE_ADDR"] = LAN
        self.fx.db.query(ub.User).filter_by(id=1).one().role = constants.ROLE_ADMIN
        self.fx.db.commit()
        self.login()
        self.assertEqual(self.post("/pin-networks", networks=NETWORKS).status_code, 200)
        self.assertTrue(self.post("/pin", pin="0123").json["ok"])

    def leave(self, client=None):
        client = client or self.client
        self.get("/logout", client)
        self.assertEqual(self.get("/", client).json["uid"], 0)
        client.token = self.get("/login", client).json["csrf"]

    def quick(self, code="0123", name="Red", client=None):
        return self.post("/pin-login", client, username=name, pin=code, next="/book/1")

    def test_both_networks(self):
        self.post("/minutes", minutes=15)
        for ip in [LAN, VPN, LAN]:
            self.leave()
            self.client.environ_base["REMOTE_ADDR"] = ip
            self.assertEqual(self.quick().json, dict(ok=True, url="/book/1"))
            info = self.get("/").json
            self.assertEqual(info["uid"], 1)
            self.client.token = info["csrf"]
            self.assertFalse(self.get().json["recent"])
            self.assertEqual(self.get().json["minutes"], 15)
            self.assertEqual(self.post("/pin", pin=None).status_code, 403)
            self.assertEqual(self.post("/pin-networks", networks=[]).status_code, 403)

    def test_denied_sources_and_browser(self):
        self.leave()
        self.client.environ_base.update(REMOTE_ADDR="203.0.113.3", HTTP_X_FORWARDED_FOR=LAN, HTTP_X_REAL_IP=LAN)
        self.assertEqual(self.quick().status_code, 403)
        self.client.environ_base.update(REMOTE_ADDR="127.0.0.1", HTTP_X_FORWARDED_FOR=VPN + ", " + LAN)
        self.assertEqual(self.quick().status_code, 403)
        self.client.environ_base.update(HTTP_X_FORWARDED_FOR=VPN, HTTP_X_REAL_IP=VPN, HTTP_X_SCHEME="https")
        peer = self.app.test_client()
        peer.environ_base.update(REMOTE_ADDR=LAN)
        peer.token = self.get("/login", peer).json["csrf"]
        for _ in range(6):
            self.assertEqual(self.quick(client=peer).json["error"], "unavailable")
            self.assertEqual(self.quick(name="Blue").json["error"], "unavailable")
        self.assertTrue(self.quick().json["ok"])

    def test_network_policy(self):
        self.assertEqual(self.get("/access/pin-networks").json["networks"], NETWORKS)
        for invalid in [["0.0.0.0/0"], ["192.168.1.1/24"], ["127.0.0.0/8"], ["::/0"], [42], "invalid"]:
            self.assertEqual(self.post("/pin-networks", networks=invalid).status_code, 400)
        self.assertEqual(self.post("/pin-networks", networks=[]).status_code, 200)
        self.leave()
        self.assertEqual(self.quick().status_code, 403)
        self.login("Blue")
        self.assertEqual(self.post("/pin-networks", networks=NETWORKS).status_code, 403)
        self.assertEqual(self.get("/access/pin-networks").status_code, 403)

    def test_forget_and_opt_out(self):
        self.assertTrue(self.post("/forget").json["ok"])
        self.assertEqual(self.get("/").json["uid"], 0)
        self.client.token = self.get("/login").json["csrf"]
        self.assertEqual(self.quick().status_code, 403)
        self.login()
        self.leave()
        self.login(remember=False)
        self.leave()
        self.assertEqual(self.quick().status_code, 403)

    def test_remote_revoke_signed_out(self):
        self.leave()
        peer = self.app.test_client()
        peer.environ_base.update(REMOTE_ADDR=VPN)
        self.login(client=peer)
        other = next(d for d in self.get(client=peer).json["devices"] if not d["current"])
        self.assertTrue(other["signed_out"])
        self.assertTrue(self.post("/devices", peer, id=other["id"]).json["ok"])
        self.assertEqual(self.quick().status_code, 403)

    def test_delay_and_reset(self):
        self.leave()
        now = int(time.time())
        with patch.object(self.access, "_now", return_value=now) as clock:
            for _ in range(3):
                self.assertEqual(self.quick("1122").json["error"], "bad_pin")
            for wait in [5, 30]:
                self.assertEqual(self.quick().json["retry_after"], wait)
                clock.return_value += wait
                self.quick("1122")
            self.assertEqual(self.quick().json["error"], "pin_blocked")
            self.login()
            self.leave()
            self.assertTrue(self.quick().json["ok"])

    def test_expiry(self):
        self.leave()
        with patch.object(self.access, "_now", return_value=int(time.time()) + 91 * 86400):
            self.assertEqual(self.quick().status_code, 403)
            self.access.prune(self.fx.path)
        self.assertEqual(self.quick().status_code, 403)

    def test_changing_pin_forgets_other_browsers_and_disabling_revokes_all(self):
        peer = self.app.test_client()
        peer.environ_base.update(REMOTE_ADDR=VPN)
        self.login(client=peer)
        self.leave(peer)
        self.assertTrue(self.post("/pin", pin="0444").json["ok"])
        self.assertEqual(self.quick("0444", client=peer).status_code, 403)
        self.assertTrue(self.post("/pin", pin=None).json["ok"])
        self.leave()
        self.assertEqual(self.quick("0444").json["error"], "unavailable")

    def test_grant_rotation_and_session_separation(self):
        from cps.pin_login import COOKIE, Grant
        from cps import household
        row = self.fx.db.query(Grant).one()
        previous = row.digest
        login = row.login
        self.leave()
        self.assertIsNone(self.fx.db.query(ub.DeviceLogin).filter_by(digest=login).first())
        result = self.quick()
        cookie = next(h for h in result.headers.getlist("Set-Cookie") if h.startswith(COOKIE + "="))
        for flag in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/"):
            self.assertIn(flag, cookie)
        self.fx.db.refresh(row)
        self.assertNotEqual(previous, row.digest)
        self.assertNotEqual(login, row.login)
        with patch.object(self.access, "_now", return_value=row.created + household.MAX_AGE):
            self.leave()
            self.assertEqual(self.quick().status_code, 403)

    def test_removed_profile_and_password_change(self):
        self.leave()
        self.fx.names.write_text('["Blue"]')
        self.assertEqual(self.quick().status_code, 403)
        self.fx.names.write_text('["Red"]')
        self.fx.db.query(ub.User).filter_by(id=1).one().password = "changed"
        self.fx.db.commit()
        self.assertEqual(self.quick().status_code, 403)

    def test_pin_rejects_missing_csrf_wrong_origin_and_route_change(self):
        self.leave()
        for headers, status in [({"Origin": fixture.ORIGIN}, 400),
                                ({"Origin": "https://example.test", "X-CSRFToken": self.client.token}, 403)]:
            self.assertEqual(self.client.post("/access/pin-login", base_url=fixture.ORIGIN,
                                              headers=headers, json={}).status_code, status)
        self.client.environ_base.update(REMOTE_ADDR="192.168.216.1")
        self.assertEqual(self.quick().status_code, 403)
        self.client.environ_base.update(REMOTE_ADDR=VPN)
        self.assertTrue(self.quick().json["ok"])
