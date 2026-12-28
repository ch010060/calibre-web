"""Isolated local-password authentication with independent browser clients."""
import json
import secrets
import time
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import AnonymousUserMixin, current_user, login_fresh, session_protected
from flask_wtf.csrf import CSRFProtect, generate_csrf
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from werkzeug.security import generate_password_hash

import cps
from cps.MyLoginManager import MyLoginManager

with NamedTemporaryFile() as gd, patch.object(cps.cli_param, "gd_path", gd.name, create=True):
    from cps import admin, constants, household, ub, web


class Guest(AnonymousUserMixin):
    id = 0


class HouseholdTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "app.db"
        self.names = self.path.with_name(".household-profiles.json")
        self.names.write_text(json.dumps(["Blue", "Guest", "Missing", "Blue", "Red"]))
        self.engine = create_engine("sqlite:///" + str(self.path))
        self.addCleanup(self.engine.dispose)
        for model in (ub.User, ub.DeviceLogin, ub.User_Sessions, ub.ProfileAvatar):
            model.__table__.create(self.engine)
        self.password = secrets.token_hex(12)
        self.key = secrets.token_bytes(32)
        self.db = Session(self.engine)
        self.addCleanup(self.db.close)
        self.config = SimpleNamespace(config_public_reg=False, config_anonbrowse=False, config_uploading=False,
                                      config_theme=1, config_authors_max=4, db_configured=True,
                                      config_login_type=0, config_allow_reverse_proxy_header_login=False,
                                      get_mail_server_configured=lambda: False)
        for p in (patch.object(ub, "session", self.db), patch.object(ub, "app_DB_path", str(self.path)),
                  patch.object(web, "config", self.config), patch.object(admin, "config", self.config),
                  patch.object(admin, "web_server", SimpleNamespace(restore_ticket=None)),
                  patch.object(web, "_", lambda phrase, **values: phrase % values if values else phrase),
                  patch.object(web, "render_title_template", self.render)):
            p.start()
            self.addCleanup(p.stop)
        for i, name in enumerate(["Red", "Blue", "Hidden", "Guest"], 1):
            self.db.add(ub.User(id=i, name=name, email=name+"@example.org",
                                role=constants.ROLE_ANONYMOUS if i == 4 else 0,
                                password=generate_password_hash(self.password)))
        self.db.commit()
        self.app = self.build()
        self.client = self.app.test_client()

    @staticmethod
    def render(template, **data):
        return dict(names=data["household_profiles"], selected=data["selected_profile"],
                    pictures=data["household_avatars"], csrf=generate_csrf())

    def build(self):
        app = Flask(__name__)
        app.secret_key = self.key
        app.testing = True
        for name in ("SESSION_REFRESH_EACH_REQUEST", "PERMANENT_SESSION_LIFETIME", "SESSION_COOKIE_SAMESITE"):
            app.config[name] = cps.app.config[name]
        app.session_interface = cps.StaticNoSessionInterface()
        lm = MyLoginManager()
        lm.anonymous_user = Guest
        lm.session_protection = "strong"
        lm.init_app(app)
        lm.user_loader(lambda uid: self.db.query(ub.User).filter_by(id=int(uid)).first())
        CSRFProtect(app)
        app.before_request(admin.before_request)
        app.add_url_rule("/login", "web.login", web.login, methods=["GET", "POST"])
        app.add_url_rule("/logout", "web.logout", web.logout)
        app.add_url_rule("/me/avatar", "web.update_avatar", web.update_avatar, methods=["POST"])
        app.add_url_rule("/avatar/<version>.jpg", "web.avatar", web.avatar)
        app.add_url_rule("/", "web.index", lambda: dict(uid=current_user.id, fresh=login_fresh(),
                                                        csrf=generate_csrf(), picture=web.profile_avatar_url()))
        return app

    def login(self, client, username="Red", remember=True):
        data = dict(username=username, password=self.password, next="/book/123",
                    csrf_token=client.get("/login").json["csrf"])
        if remember:
            data["remember_me"] = "on"
        response = client.post("/login", data=data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/book/123"))
        return response

    def test_opt_in_list_and_retry(self):
        info = self.client.get("/login").json
        self.assertEqual(info["names"], ["Blue", "Red"])
        for name in ("Blue", "Hidden"):
            data = dict(username=name, password="", csrf_token=info["csrf"])
            result = self.client.post("/login", data=data).json
            self.assertEqual(result["selected"], name if name == "Blue" else "")
        self.assertEqual(self.db.query(ub.DeviceLogin).count(), 0)
        self.config.config_login_type = constants.LOGIN_OAUTH
        self.assertFalse(self.client.get("/login").json["names"])
        self.config.config_login_type = constants.LOGIN_STANDARD
        self.names.write_text("invalid")
        self.assertFalse(self.client.get("/login").json["names"])

    def test_browser_reopen_restart_and_network_change(self):
        client = self.client
        response = self.login(client)
        self.assertIn("Expires=", response.headers["Set-Cookie"])
        self.assertEqual(self.db.query(ub.User_Sessions).count(), 0)
        client.cookie_jar.clear_session_cookies()
        self.db.close()
        client.application = self.build()
        self.assertEqual(client.get("/").json["uid"], 1)
        self.assertNotIn("Set-Cookie", client.get("/").headers)
        client.environ_base.update(REMOTE_ADDR="192.0.2.2", HTTP_USER_AGENT="UpdatedBrowser")
        with session_protected.connected_to(self.on_network_change, client.application):
            self.changes = 0
            info = client.get("/").json
            repeat = client.get("/")
            self.assertEqual(self.changes, 1)
        self.assertNotIn("Set-Cookie", repeat.headers)
        self.assertFalse(repeat.json["fresh"])
        self.assertEqual(info["uid"], 1)
        self.assertFalse(info["fresh"])
        self.assertEqual(client.get("/").json["uid"], 1)

    def on_network_change(self, sender, **kwargs):
        self.changes += 1

    def test_worker_update_cannot_rotate_the_device_cookie(self):
        self.app.add_url_rule("/sw.js", "web.service_worker", web.service_worker)
        self.login(self.client)
        device = self.db.query(ub.DeviceLogin).one()
        previous = device.last_seen
        with patch("time.time", return_value=previous + household.DAY + 1):
            response = self.client.get("/sw.js", headers={"User-Agent": "Worker updater"})
            self.addCleanup(response.close)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("Set-Cookie", response.headers)
            self.assertEqual(device.last_seen, previous)
            page = self.client.get("/")
            self.assertTrue(page.json["fresh"])
            self.assertIn("Set-Cookie", page.headers)
            self.assertGreater(device.last_seen, previous)

    def test_only_remembered_sign_in_extends_flask_default_lifetime(self):
        temporary = self.app.test_client()
        self.login(temporary, remember=False)
        self.login(self.client)
        with patch("time.time", return_value=time.time() + 45 * household.DAY):
            self.assertEqual(self.client.get("/").json["uid"], 1)
            self.assertEqual(temporary.get("/").json["uid"], 0)

    def test_no_return_target(self):
        data = dict(username="Blue", password=self.password, csrf_token=self.client.get("/login").json["csrf"])
        response = self.client.post("/login", data=data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/"))

    def test_unchecked_is_browser_only(self):
        self.login(self.client, remember=False)
        self.assertEqual(self.client.get("/").json["uid"], 1)
        self.assertEqual(self.db.query(ub.DeviceLogin).count(), 0)
        self.client.cookie_jar.clear_session_cookies()
        self.assertEqual(self.client.get("/").json["uid"], 0)

    def test_independent_devices_and_password_change(self):
        other = self.app.test_client()
        for client in (self.client, other):
            self.login(client)
        self.assertEqual(self.db.query(ub.DeviceLogin).count(), 2)
        self.client.get("/logout")
        self.assertEqual(self.client.get("/").json["uid"], 0)
        self.assertEqual(other.get("/").json["uid"], 1)
        self.assertEqual(self.db.query(ub.DeviceLogin).count(), 1)
        self.db.query(ub.User).filter_by(id=1).one().password = generate_password_hash(secrets.token_hex())
        self.db.commit()
        self.assertEqual(other.get("/").json["uid"], 0)
        self.assertEqual(self.db.query(ub.DeviceLogin).count(), 0)

    def test_expiry_and_rolling_renewal(self):
        self.login(self.client)
        row = self.db.query(ub.DeviceLogin).one()
        row.created -= 2 * household.DAY
        row.last_seen = row.created
        self.db.commit()
        self.assertIn("Set-Cookie", self.client.get("/").headers)
        self.assertGreater(row.last_seen, row.created)
        row.created -= household.MAX_AGE
        self.db.commit()
        self.assertEqual(self.client.get("/").json["uid"], 0)
        self.login(self.client)
        self.db.query(ub.DeviceLogin).update({"last_seen": 0})
        self.db.commit()
        self.assertEqual(self.client.get("/").json["uid"], 0)

    def test_daily_prune_only_expired(self):
        self.login(self.client)
        self.db.add(ub.DeviceLogin(digest=secrets.token_hex(32), user_id=2, created=0, last_seen=0))
        self.db.commit()
        household.prune(self.path)
        self.assertEqual(self.db.query(ub.DeviceLogin).one().user_id, 1)

    def upload(self, client, size=384):
        buf = BytesIO()
        Image.new("RGB", (size, size)).save(buf, "JPEG", exif=b"Exif\0\0removed")
        buf.seek(0)
        return client.post("/me/avatar", data={"avatar": (buf, "crop.jpg"), "csrf_token": client.get("/").json["csrf"]})

    def test_avatar_privacy_reset_and_version(self):
        client, guest = self.client, self.app.test_client()
        self.login(client)
        self.assertEqual(client.post("/me/avatar", data={"reset": "1"}).status_code, 400)
        self.assertEqual(self.upload(client, 100).status_code, 400)
        url = self.upload(client).json["url"]
        self.assertEqual(client.get("/").json["picture"], url)
        self.assertEqual(guest.get("/login").json["pictures"]["Red"], url)
        image = guest.get(url)
        self.assertEqual(image.mimetype, "image/jpeg")
        self.assertNotIn(b"Exif", image.data)
        self.assertEqual(Image.open(BytesIO(image.data)).size, (384, 384))
        self.assertNotEqual(self.upload(client).json["url"], url)
        self.assertEqual(guest.get(url).status_code, 404)
        reset = client.post("/me/avatar", data={"csrf_token": client.get("/").json["csrf"], "reset": "1"})
        self.assertIsNone(reset.json["url"])
        self.assertIsNone(guest.get("/login").json["pictures"]["Red"])
        self.login(guest, "Hidden")
        private = self.upload(guest).json["url"]
        self.assertEqual(guest.get(private).status_code, 200)
        self.assertEqual(client.get(private).status_code, 404)
        self.assertEqual(self.app.test_client().get(private).status_code, 404)
