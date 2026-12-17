"""Render the actual login and lock screens against synthetic HTTPS routes."""
import unittest
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_profile_avatar_ui import profile_html
    from .test_library_controls import ROOT, serve_library, sync_playwright
else:
    from test_profile_avatar_ui import profile_html
    from test_library_controls import ROOT, serve_library, sync_playwright


def screen(template="login.html", **context):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=str, last_modified=str, get_cover_srcset=str,
                       get_series_srcset=str, cache_timestamp=str)
    env.globals.update(
        _=str, csrf_token=lambda: "test-csrf", get_flashed_messages=lambda **kw: [],
        url_for=lambda endpoint, **kw: "/static/" + kw["filename"] if endpoint == "static" else "/" + endpoint)
    return env.get_template(template).render(
        g=dict(user=dict(locale="zh_Hant_TW", is_authenticated=False, is_anonymous=True), current_theme=1),
        page="login", instance="Library", request=dict(method="GET"), next_url="/shelf",
        household_profiles=["Birch", "Ocean"], config=dict(config_login_type=0),
        pk_base="/access", pk_enabled=True, name="Birch", **context)


class PasskeyTemplateTest(unittest.TestCase):
    def test_login_options(self):
        html = screen()
        self.assertIn('id="pk-direct"', html)
        self.assertIn('id="pk-account"', html)
        self.assertIn('autocomplete="current-password"', html)
        self.assertNotIn('id="pk-code"', html)

    def test_no_pin_in_reauth(self):
        self.assertIn('id="pk-code"', screen("household_locked.html"))
        for options in (dict(reauth=True), dict(pin_blocked=True)):
            self.assertNotIn('id="pk-code"', screen("household_locked.html", **options))

    def test_locked_screen_omits_unavailable_verification_method(self):
        html = screen("household_locked.html", pk_can_verify=False, pin_blocked=True)
        self.assertIn("PIN 已暫停，請使用帳號密碼解鎖。", html)
        self.assertIn('data-can-verify="0"', html)


@unittest.skipUnless(sync_playwright, "Browser tests require Playwright")
class PasskeyUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runner = sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        cls.browser = runner.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open(self, html, state=None):
        self.calls = []
        page = self.browser.new_page(viewport=dict(width=390, height=740), has_touch=True)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)

        def route_request(route):
            request = route.request
            path = urlsplit(request.url).path
            if path.startswith("/access"):
                self.calls.append((path, request.post_data_json, request.headers.get("x-csrftoken")))
                if state:
                    return route.fulfill(json=state if path == "/access" else {"ok": True})
                return route.fulfill(status=403, json={"error": "bad_pin"})
            return serve_library(route, html)

        page.route("**/*", route_request)
        page.goto("https://library.test")
        return page

    def test_choose_profile_and_fallback(self):
        page = self.open(screen())
        page.locator("#pk-direct").tap()
        page.locator(".household-profile").first.tap()
        page.locator("#pk-account").tap()
        page.wait_for_function("document.querySelector('#pk-account').disabled === false")
        self.assertEqual([call[1].get("username") for call in self.calls], [None, "Birch"])
        self.assertTrue(page.locator("#password").is_editable())

    def test_four_digit_unlock(self):
        page = self.open(screen("household_locked.html"))
        for digit in "0123":
            page.get_by_role("button", name=digit, exact=True).tap()
        page.locator("#pk-status").get_by_text("PIN", exact=False).wait_for()
        self.assertEqual(self.calls, [("/access/unlock", {"pin": "0123"}, "test-csrf")])
        self.assertEqual(page.locator("#pk-code").input_value(), "")

    def test_manage_account(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.globals.update(
            _=str, csrf_token=lambda: "test-csrf", url_for=lambda endpoint, **kw:
            "/static/" + kw["filename"] if endpoint == "static" else "/" + endpoint)
        html = env.from_string(
            """<!doctype html><meta charset="utf-8">
               <link rel="stylesheet" href="/static/css/household-access.css">
               {% include 'household_settings.html' %}
               {% include 'household_access.html' %}"""
        ).render(page="me", g=dict(user=dict(locale="zh_TW")), tw=True,
                 search_account=True, pk_base="/access")
        page = self.open(html, dict(
            name="Birch", pin=False, recent=True, minutes=0, remembered=True,
            devices=[dict(label="Safari", current=True, id=1, last_seen=100)],
            keys=[dict(id=7, label="<b>Key</b>", created=100, last_used=None)]))
        page.get_by_text("<b>Key</b>").wait_for()
        page.locator("#pk-pin").click()
        page.fill("#pk-new-pin", "0099")
        page.fill("#pk-repeat", "0099")
        page.locator("#pk-save").click()
        page.wait_for_function("!document.querySelector('#pk-editor').open")
        self.assertIn(("/access/pin", {"pin": "0099"}, "test-csrf"), self.calls)
        self.assertFalse(page.evaluate("document.body.scrollWidth > innerWidth"))

    def test_password_save_verifies_before_submitting_once(self):
        for profile in (True, False):
            with self.subTest(profile=profile):
                page = self.open(profile_html(profile=profile, household=True), dict(
                    name="Demo", pin=False, recent=False, minutes=0, remembered=False, devices=[], keys=[]))
                page.evaluate("""() => {
                    window.saved = [];
                    document.querySelector('[data-pk-password]').addEventListener('submit', event => {
                        if (!event.defaultPrevented) window.saved.push(event.target.elements.email.value);
                        event.preventDefault();
                    });
                }""")
                page.fill("#email", "updated@example.org")
                page.fill("#password", "new-test-value")
                page.click("#user_submit")
                page.click("#pk-reauth [data-cancel]")
                self.assertEqual(page.evaluate("window.saved"), [])
                self.assertEqual(page.input_value("#password"), "new-test-value")
                page.click("#user_submit")
                page.fill("#pk-reauth input", "old-test-value")
                page.click("#pk-reauth [type=submit]")
                page.wait_for_function("window.saved.length === 1")
                self.assertEqual(page.evaluate("window.saved"), ["updated@example.org"])

    def test_manual_lock_reaches_reader_tab(self):
        context = self.browser.new_context()
        self.addCleanup(context.close)
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.globals.update(_=str, csrf_token=lambda: "test-csrf",
                           url_for=lambda endpoint, **kw: "/static/" + kw["filename"])
        activity = env.get_template("household_activity.html")
        calls = []

        def route_request(route):
            path = urlsplit(route.request.url).path
            if path in ("/", "/read"):
                html = activity.render(g=dict(user=dict(locale="zh_TW")), pk_reader=path == "/read",
                                       pk_base="/access", pk_lockable=True, pk_minutes=0)
                return route.fulfill(content_type="text/html", body=(
                    '<meta charset="utf-8"><ul><li><a id="logout">Logout</a></li></ul>' + html))
            if path == "/access/locked":
                return route.fulfill(content_type="text/html", body="Locked")
            if path == "/access/lock":
                calls.append(route.request.method)
                return route.fulfill(json={"ok": True})
            return serve_library(route, "")

        context.route("**/*", route_request)
        main, reader = context.new_page(), context.new_page()
        reader.goto("https://library.test/read")
        main.goto("https://library.test/")
        main.locator("#pk-lock").click(timeout=4000)
        for page in (reader, main):
            page.get_by_text("Locked").wait_for(timeout=4000)
        self.assertEqual(calls, ["POST"])
