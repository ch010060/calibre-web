"""Exercise mobile profile actions with the application's actual image policy."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from flask import Flask, Response

if __package__:
    from .test_page_favorites import web
    from .test_pk_ui import screen
    from .test_profile_avatar_ui import picture, profile_html, serve_library, sync_playwright
else:
    from test_page_favorites import web
    from test_pk_ui import screen
    from test_profile_avatar_ui import picture, profile_html, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser tests require Playwright")
class ProfileActions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runner = sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        cls.browser = runner.webkit.launch()
        cls.addClassCleanup(cls.browser.close)
        app = Flask(__name__)
        app.add_url_rule("/me", "web.profile", web.profile)
        config = SimpleNamespace(config_trustedhosts="", config_use_google_drive=False)
        with app.test_request_context("/me"), patch.object(web, "config", config):
            cls.policy = web.add_security_headers(Response()).headers["Content-Security-Policy"]

    def profile(self, remembered=True):
        page = self.browser.new_page(viewport=dict(width=390, height=844), is_mobile=True, has_touch=True)
        self.addCleanup(page.close)
        page.set_default_timeout(3000)
        self.posts = []
        self.lockable = False
        html = profile_html(household=True)
        if remembered:
            html += screen("household_activity.html", pk_lockable=False, pk_minutes=0)

        def serve(route):
            path = urlsplit(route.request.url).path
            if route.request.method == "POST":
                self.posts.append(path)
            if path == "/me":
                return route.fulfill(body=html, content_type="text/html",
                                     headers={"Content-Security-Policy": self.policy})
            if path == "/access":
                return route.fulfill(json=dict(name="Demo", pin=True, remembered=remembered,
                                               minutes=0, keys=[], devices=[], recent=True))
            if path == "/access/status":
                return route.fulfill(json=dict(lockable=self.lockable, minutes=0, locked=False))
            if path == "/access/lock":
                return route.fulfill(json={"ok": True})
            if path == "/web.update_avatar":
                return route.fulfill(json={"url": "/cover/1?v=2"})
            return serve_library(route, "")

        page.route("**/*", serve)
        page.goto("https://library.test/me")
        page.locator("#pk-options").wait_for()
        return page

    def test_preview_under_profile_policy(self):
        page = self.profile()
        for fmt in ("JPEG", "PNG", "WEBP"):
            page.set_input_files("#avatar-file", picture(fmt))
            page.wait_for_selector("#avatar-dialog[open], #avatar-status:not(:empty)")
            self.assertTrue(page.is_visible("#avatar-crop canvas"), page.inner_text("#avatar-status"))
            self.assertFalse(self.posts)
            page.tap("#avatar-save" if fmt == "WEBP" else "#avatar-cancel")
            page.locator("#avatar-dialog").wait_for(state="hidden")
        self.assertEqual(self.posts, ["/web.update_avatar"])
        self.assertTrue(page.is_visible("#account-avatar"))

    def test_mobile_menu_picture_follows_upload_and_reset(self):
        page = self.profile()
        toggle = page.locator("#library-nav .navbar-toggle")
        mobile = toggle.locator("img")
        fallback = "el => getComputedStyle(el, '::before').content"
        self.assertNotEqual(toggle.evaluate(fallback), "none")
        page.set_input_files("#avatar-file", picture())
        page.tap("#avatar-save")
        page.locator("#avatar-dialog").wait_for(state="hidden")
        self.assertTrue(mobile.is_visible())
        self.assertEqual(mobile.get_attribute("src"), "/cover/1?v=2")
        self.assertEqual(toggle.evaluate(fallback), "none")
        toggle.tap()
        sidebar = page.locator(".profileDrop #account-avatar")
        sidebar.wait_for()
        self.assertEqual(sidebar.get_attribute("src"), mobile.get_attribute("src"))
        page.locator(".navbar-collapse.in").wait_for()
        page.touchscreen.tap(370, 340)
        page.locator(".navbar-collapse.in").wait_for(state="hidden")
        page.route("**/web.update_avatar", lambda route: route.fulfill(json={"url": None}))
        page.tap("#avatar-reset")
        page.tap("#avatar-save")
        page.locator("#avatar-dialog").wait_for(state="hidden")
        self.assertTrue(mobile.is_hidden())
        self.assertIsNone(mobile.get_attribute("src"))
        self.assertIsNone(sidebar.get_attribute("src"))
        self.assertNotEqual(toggle.evaluate(fallback), "none")

    def test_lock_button_tracks_pin_and_uses_existing_lock(self):
        page = self.profile()
        button = page.locator("#pk-lock-now")
        self.assertTrue(button.is_hidden())
        for self.lockable in (True, False, True):
            with page.expect_response("**/access/status"):
                page.evaluate("window.dispatchEvent(new Event('household-settings'))")
            button.wait_for(state="visible" if self.lockable else "hidden")
        button.tap()
        page.wait_for_url("**/access/locked?next=%2Fme")
        self.assertEqual(self.posts, ["/access/lock"])

    def test_temporary_session_has_no_lock_action(self):
        page = self.profile(remembered=False)
        self.assertTrue(page.is_hidden("#pk-lock-now"))
        self.assertTrue(page.is_visible("#pk-temp"))
