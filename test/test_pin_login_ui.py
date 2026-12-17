"""PIN entry shares a keypad with the lock screen but starts a new login."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_pk_ui import screen, serve_library, sync_playwright
else:
    from test_pk_ui import screen, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser tests require Playwright")
class PinLoginUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runner = sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        cls.browser = runner.webkit.launch()
        cls.addClassCleanup(cls.browser.close)

    def open(self, replies, locked=False, webauthn=True):
        self.calls = []
        html = screen("household_locked.html") if locked else screen(pk_pin_user="Birch")
        page = self.browser.new_page(viewport=dict(width=390, height=740), has_touch=True)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        if not webauthn:
            page.add_init_script("Object.defineProperty(window, 'PublicKeyCredential', {value: undefined})")

        def handle(route):
            req = route.request
            path = urlsplit(req.url).path
            if req.method == "POST":
                self.calls.append((path, req.post_data_json, req.headers.get("x-csrftoken")))
                reply = replies.pop(0)
                return route.fulfill(status=403 if "error" in reply else 200, json=reply)
            return serve_library(route, html)

        page.route("**/*", handle)
        page.goto("https://library.test")
        if not locked:
            page.get_by_role("button", name="Birch").tap()
        return page

    def test_enrolled_tap_and_keyboard(self):
        page = self.open([dict(error="bad_pin"), dict(ok=True, url="/shelf")])
        code = page.locator("#pk-login-code")
        self.assertTrue(code.is_visible())
        self.assertFalse(page.locator("#password").is_visible())
        self.assertTrue(page.locator("#pk-account").is_visible())
        self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth"))
        for digit in "001":
            page.locator(f'[data-digit="{digit}"]').tap()
        page.locator("#pk-erase").tap()
        self.assertEqual(code.input_value(), "00")
        self.assertFalse(self.calls)
        for digit in "98":
            page.locator(f'[data-digit="{digit}"]').tap()
        page.get_by_text("PIN 不正確", exact=False).wait_for()
        self.assertEqual(code.input_value(), "")
        self.assertEqual(self.calls, [("/access/pin-login",
                                      dict(username="Birch", pin="0098", next="/shelf"), "test-csrf")])
        page.keyboard.type("0099")
        page.wait_for_url("https://library.test/shelf")
        self.assertEqual(len(self.calls), 2)

    def test_switch_and_password_fallback(self):
        page = self.open([])
        page.keyboard.type("02")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Ocean").tap()
        self.assertFalse(page.locator("#pk-login-code").is_visible())
        self.assertTrue(page.locator("#password").is_editable())
        page.locator("#household-back").tap()
        page.get_by_role("button", name="Birch").tap()
        self.assertEqual(page.locator("#pk-login-code").input_value(), "")
        page.locator("#pk-login-password").tap()
        self.assertTrue(page.locator("#password").is_editable())
        self.assertFalse(self.calls)

    def test_stale_grant_falls_back_even_without_passkey_support(self):
        page = self.open([dict(error="unavailable")], webauthn=False)
        self.assertFalse(page.locator("#pk-account").is_visible())
        page.keyboard.type("00")
        page.keyboard.press("Enter")
        self.assertFalse(self.calls)
        page.keyboard.type("14")
        page.locator("#password").wait_for()
        self.assertEqual(len(self.calls), 1)
        page.locator("#household-back").tap()
        page.get_by_role("button", name="Birch").tap()
        self.assertFalse(page.locator("#pk-login-code").is_visible())
        self.assertTrue(page.locator("#password").is_editable())

    def test_backoff_and_paused_pin(self):
        for locked in (False, True):
            with self.subTest(locked=locked):
                page = self.open([dict(error="wait", retry_after=1), dict(error="pin_blocked")], locked)
                code = page.locator("#pk-code" if locked else "#pk-login-code")
                code.fill("0088")
                page.get_by_text("秒後", exact=False).wait_for()
                page.locator('[data-digit="1"]').evaluate("key => key.click()")
                self.assertEqual(code.input_value(), "")
                code.fill("0099")
                page.get_by_text("PIN 已暫停", exact=False).wait_for()
                self.assertFalse(code.is_visible())
                self.assertTrue(page.locator('input[name="password"]').is_visible())
                self.assertEqual([path for path, _, _ in self.calls],
                                 ["/access/unlock" if locked else "/access/pin-login"] * 2)

    def test_wait_does_not_steal_focus_from_password(self):
        page = self.open([dict(error="wait", retry_after=1)], locked=True)
        page.locator("#pk-code").fill("0033")
        page.get_by_text("秒後", exact=False).wait_for()
        page.locator("summary").click()
        password = page.locator('input[name="password"]')
        password.focus()
        page.wait_for_function("!document.getElementById('pk-code').disabled")
        self.assertTrue(password.evaluate("node => node === document.activeElement"))
