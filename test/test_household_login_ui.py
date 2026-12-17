"""Exercise the real login layout with synthetic accounts and intercepted requests."""
import unittest
from urllib.parse import parse_qs

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


def login_page(profiles=("Aster", "Birch"), selected="", retry=False, theme=1, mode=0):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=str, last_modified=str, get_cover_srcset=str,
                       get_series_srcset=str, cache_timestamp=str)
    env.globals.update(
        _=str, csrf_token=lambda: "test-csrf",
        get_flashed_messages=lambda **kw: [("error", "Try again")] if retry else [],
        url_for=lambda endpoint, **kw: "/static/" + kw["filename"] if endpoint == "static" else "/" + endpoint)
    user = dict(locale="zh_Hant_TW", is_authenticated=False, is_anonymous=True)
    return env.get_template("login.html").render(
        page="login", instance="Calibre-Web", g=dict(user=user, current_theme=theme),
        request=dict(method="POST" if retry else "GET"), next_url="/shelf?sort=name&dir=asc",
        config=dict(config_login_type=mode, config_remote_login=mode == 2), mail=True, oauth_check=[1, 2],
        household_profiles=profiles, selected_profile=selected, household_avatars={"Birch": "/cover/2"})


class HouseholdTemplateTest(unittest.TestCase):
    def test_manual_login_and_escaping(self):
        html = login_page(profiles=())
        self.assertNotIn("household-picker", html)
        self.assertNotIn("household-login.js", html)
        self.assertIn('autocomplete="username"', html)
        self.assertIn('autocomplete="current-password"', html)
        self.assertIn('name="remember_me" checked', html)
        self.assertNotIn("<example>", login_page(profiles=("<example>",)))


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class HouseholdLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_login(self, html, **options):
        page = self.browser.new_page(**options)
        self.addCleanup(page.close)
        page.route("**/*", lambda route: serve_library(route, html))
        page.goto(SITE)
        return page

    def test_profile_keyboard_and_post(self):
        page = self.open_login(login_page())
        self.assertFalse(page.locator("#household-form").is_visible())
        page.get_by_role("button", name="Aster").press("Enter")
        self.assertTrue(page.locator("#password").evaluate("node => node === document.activeElement"))
        self.assertFalse(page.locator("#username").is_editable())
        page.locator("#password").fill("synthetic")
        with page.expect_request(lambda req: req.method == "POST") as submitted:
            page.locator("#password").press("Enter")
        self.assertEqual(parse_qs(submitted.value.post_data), {
            "username": ["Aster"], "password": ["synthetic"], "remember_me": ["on"],
            "csrf_token": ["test-csrf"], "next": ["/shelf?sort=name&dir=asc"]})

    def test_tablet_back_manual_and_forgot(self):
        page = self.open_login(login_page(), viewport=dict(width=820, height=1180), has_touch=True)
        page.get_by_role("button", name="Birch").tap()
        self.assertTrue(page.locator("#household-form img").is_visible())
        page.locator("#password").fill("synthetic")
        page.locator("#household-back").tap()
        page.locator("#household-manual").tap()
        self.assertEqual(page.locator("#password").input_value(), "")
        self.assertTrue(page.locator("#username").is_editable())
        page.locator("#username").fill("Other")
        with page.expect_request(lambda req: req.method == "POST") as submitted:
            page.locator("[name=forgot]").tap()
        self.assertEqual(parse_qs(submitted.value.post_data)["forgot"], ["forgot"])

    def test_image_fallback_and_session_only(self):
        page = self.open_login(login_page().replace("/cover/2", "/unavailable"))
        profile = page.get_by_role("button", name="Birch")
        self.assertTrue(profile.locator("svg").is_visible())
        self.assertFalse(profile.locator("img").is_visible())
        profile.click()
        self.assertTrue(page.locator("#household-form svg").is_visible())
        page.locator("[name=remember_me]").uncheck()
        page.locator("#password").fill("synthetic")
        with page.expect_request(lambda req: req.method == "POST") as submitted:
            page.locator("[name=submit]").click()
        self.assertNotIn("remember_me", parse_qs(submitted.value.post_data))

    def test_retry_and_fallback(self):
        page = self.open_login(login_page(selected="Aster", retry=True))
        self.assertEqual(page.locator("#username").input_value(), "Aster")
        self.assertTrue(page.locator("#password").is_visible())
        self.assertTrue(page.locator("#flash_danger").is_visible())
        page.locator("#password").press("Escape")
        self.assertTrue(page.locator("#household-picker").is_visible())
        manual = self.open_login(login_page(retry=True))
        self.assertTrue(manual.locator("#username").is_editable())
        fallback = self.open_login(login_page(mode=2, theme=0), java_script_enabled=False)
        self.assertTrue(fallback.locator("#username").is_visible())
        self.assertTrue(fallback.locator("#password").is_visible())
        for selector in (".github", ".google", "#remote_login"):
            self.assertTrue(fallback.locator(selector).is_visible())
