"""Extra checks for high-impact account and library actions after PIN sign-in."""
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.parse import urlsplit

from flask import Flask, request
from jinja2 import Environment, FileSystemLoader

from cps.reauth_policy import needs_verification

import test_pk_access as fixture
from test_household import constants, ub

if __package__:
    from .test_library_controls import ROOT, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, serve_library, sync_playwright


class SensitiveActionsTest(TestCase):
    def check(self, endpoint, expected, method="POST", **kwargs):
        app = Flask(__name__)
        app.add_url_rule("/", endpoint, lambda: "", methods=[method])
        with self.subTest(endpoint=endpoint, method=method, kwargs=kwargs):
            with app.test_request_context("/", method=method, **kwargs):
                user = SimpleNamespace(email="reader@example.org", name="Reader")
                self.assertIs(needs_verification(request, user), expected)

    def test_account_and_server_changes(self):
        for name in ("edit_user", "edit_list_user", "new_user", "delete_user", "add_restriction",
                     "delete_restriction", "edit_restriction", "update_view_configuration",
                     "ajax_config", "ajax_db_config", "update_mailsettings", "update_scheduledtasks",
                     "import_ldap_users", "get_updater_status"):
            self.check("admin." + name, True)
            self.check("admin." + name, False, "GET")
        for parameter in (0, 1, 2):
            self.check("admin.shutdown", True, json={"parameter": parameter})
        self.check("web.profile", True, data={"email": "changed@example.org"})
        self.check("web.profile", True, data={"name": "Renamed"})
        self.check("web.profile", False, data={"email": "reader@example.org", "name": "Reader", "locale": "en"})
        self.check("kobo_auth.generate_auth_token", True, "GET")
        self.check("kobo_auth.delete_auth_token", True)
        self.check("remotelogin.verify_token", True, "GET")

    def test_file_changes_and_cleanup(self):
        for name in ("delete_book_from_details", "delete_book_ajax", "merge_list_book"):
            self.check("edit-book." + name, True)
        for name, actions in (("database_maintenance", ("cleanup",)), ("thumbnail_maintenance", ("cleanup", "migrate")),
                              ("search_maintenance", ("sync", "repair", "rebuild")), ("orphan_review", ("quarantine",))):
            for action in actions:
                self.check("admin." + name, True, json={"action": action})
            self.check("admin." + name, False, json={"action": "scan"})
            self.check("admin." + name, False, json={"action": []})
            self.check("admin." + name, False, "GET")

    def test_reading_and_sync_are_unaffected(self):
        self.check("admin.admin", False, "GET")
        self.check("admin.database_maintenance", False, json={"action": "backup"})
        for endpoint in ("admin.load_dialogtexts", "admin.update_table_settings", "kobo.sync",
                         "edit-book.simulate_merge_list_book", "web.update_avatar", "shelf.add_to_shelf"):
            self.check(endpoint, False)


class StepUpGuardTest(TestCase):
    get = fixture.AccessTest.get
    post = fixture.AccessTest.post

    def test_pin_session_must_step_up_before_admin_or_delete(self):
        fixture.AccessTest.setUp(self)
        calls = []
        for endpoint in ("admin.shutdown", "admin.edit_list_user", "edit-book.delete_book_ajax"):
            self.app.add_url_rule("/" + endpoint, endpoint, lambda: calls.append(request.endpoint) or "", methods=["POST"])
        self.client.environ_base["REMOTE_ADDR"] = "192.168.1.23"
        self.fx.db.query(ub.User).filter_by(id=1).one().role = constants.ROLE_ADMIN
        self.fx.db.commit()
        fixture.AccessTest.login(self)
        self.assertEqual(self.post("/pin-networks", networks=["192.168.1.0/24"]).status_code, 200)
        self.assertTrue(self.post("/pin", pin="0123").json["ok"])
        self.get("/logout")
        self.client.token = self.get("/login").json["csrf"]
        self.assertTrue(self.post("/pin-login", username="Red", pin="0123").json["ok"])
        self.client.token = self.get("/").json["csrf"]
        self.assertFalse(self.get("/access/status").json["verified_recent"])

        def send(endpoint):
            return self.client.post("/" + endpoint, json={}, base_url=fixture.ORIGIN,
                                    headers={"X-CSRFToken": self.client.token, "Origin": fixture.ORIGIN})

        for endpoint in ("admin.shutdown", "admin.edit_list_user", "edit-book.delete_book_ajax"):
            response = send(endpoint)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json["error"], "reauth_required")
        self.assertEqual(calls, [])
        self.assertEqual(self.get("/book/1").status_code, 200)
        self.assertTrue(self.post("/password", password=self.fx.password).json["ok"])
        self.assertTrue(self.get("/access/status").json["verified_recent"])
        self.assertEqual(send("admin.shutdown").status_code, 200)
        with patch.object(self.access, "_now", return_value=self.access._now() + self.access.RECENT):
            self.assertEqual(send("admin.shutdown").status_code, 403)
        self.assertEqual(calls, ["admin.shutdown"])


@skipUnless(sync_playwright, "Browser tests require Playwright")
class StepUpUITest(TestCase):
    def test_confirm_cancel_and_reuse(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.globals.update(_=str, csrf_token=lambda: "csrf", url_for=lambda endpoint, **kw: "/static/" + kw["filename"])
        html = """<!doctype html>
            <script src="/static/js/libs/jquery.min.js"></script>
            <script src="/static/js/libs/bootstrap.min.js"></script>
            <button data-toggle="modal" data-target="#confirm">Open</button>
            <div id="confirm" class="modal" tabindex="-1"><div class="modal-dialog">
              <button id="shutdown" data-dismiss="modal">Stop</button>
            </div></div>
            <form id="edit" method="post" role="form"><button type="submit">Save</button></form>
            <script>
              window.actions = [];
              document.getElementById('shutdown').onclick = () => window.actions.push('stop');
              document.getElementById('edit').onsubmit = event => {
                event.preventDefault();
                window.actions.push('save');
              };
            </script>"""
        html += env.get_template("household_access.html").render(
            search_account=True, g=dict(user=dict(id=1, locale="en")), pk_base="/access",
            request=dict(endpoint="admin.edit_user"))
        verified = False

        def handle(route):
            nonlocal verified
            path = urlsplit(route.request.url).path
            if path == "/access/status":
                return route.fulfill(json=dict(user_id=1, verified_recent=verified))
            if path == "/access/password":
                verified = True
                return route.fulfill(json={"ok": True})
            return serve_library(route, html)

        with sync_playwright() as playwright:
            browser = playwright.webkit.launch()
            page = browser.new_page()
            page.set_default_timeout(3500)
            page.route("**/*", handle)
            page.goto("https://library.test")
            page.click("button[data-toggle]")
            page.click("#shutdown")
            page.click("#pk-reauth [data-cancel]")
            self.assertEqual(page.evaluate("window.actions"), [])
            page.click("#shutdown")
            page.fill("#pk-reauth input", "test-only")
            page.click("#pk-reauth button[type=submit]")
            page.wait_for_function("window.actions.length === 1")
            page.click("#edit button")
            page.wait_for_function("window.actions.length === 2")
            self.assertEqual(page.evaluate("window.actions"), ["stop", "save"])
            browser.close()
