"""Check enrollment and account-wide pause with isolated HTTPS responses."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_library_controls import serve_library, sync_playwright
    from .test_pk_ui import screen
    from .test_profile_avatar_ui import profile_html
else:
    from test_library_controls import serve_library, sync_playwright
    from test_pk_ui import screen
    from test_profile_avatar_ui import profile_html


@unittest.skipUnless(sync_playwright, "Browser tests require Playwright")
class PasskeySetupUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runner = sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        cls.browser = runner.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open(self, prompt=False, enrolled=False):
        html = (screen("household_access.html", search_account=True, pk_suggest=True)
                if prompt else profile_html(household=True))
        page = self.browser.new_page(viewport=dict(width=390, height=740), has_touch=True)
        self.addCleanup(page.close)
        page.set_default_timeout(3500)
        self.posts = []
        key = dict(id=1, label="Tablet", created=100, last_used=None)
        state = dict(name="Demo", keys=[key] if enrolled else [], paused=False, recent=True,
                     remembered=False, minutes=0, devices=[], pin=False)

        def handle(route):
            request = route.request
            path = urlsplit(request.url).path
            if path == "/access":
                return route.fulfill(json=state)
            if not path.startswith("/access/"):
                return serve_library(route, html)
            body = request.post_data_json
            self.posts.append((path, body))
            if path == "/access/begin":
                return route.fulfill(json=dict(
                    challenge="Y2hhbGxlbmdl", rp=dict(id="library.test", name="Library"),
                    user=dict(id="ZGVtbw", name="Demo", displayName="Demo"),
                    pubKeyCredParams=[dict(type="public-key", alg=-7)],
                    authenticatorSelection=dict(authenticatorAttachment="platform", userVerification="required")))
            if path == "/access/finish":
                state["keys"] = [key]
            if path == "/access/passkey-mode":
                state["paused"] = not body["enabled"]
            return route.fulfill(json={"ok": True})

        page.route("**/*", handle)
        page.add_init_script("""(() => {
            PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable = async () => true;
            navigator.credentials.create = async () => {
                if (window.cancelRegistration) throw new DOMException('Cancelled', 'NotAllowedError');
                return {toJSON: () => ({type: 'public-key', authenticatorAttachment: 'platform'})};
            };
        })()""")
        page.goto("https://library.test/")
        return page

    def test_prompt_cancel_and_retry_in_place(self):
        page = self.open(prompt=True)
        enroll = page.locator("#pk-suggest [data-enroll]")
        page.evaluate("window.cancelRegistration = true")
        enroll.tap()
        page.locator("#pk-suggest [role=status]:not(:empty)").wait_for()
        self.assertEqual([path for path, _ in self.posts], ["/access/begin"])
        page.evaluate("window.cancelRegistration = false")
        with page.expect_response("**/access/finish"):
            enroll.tap()
        self.assertEqual(page.url, "https://library.test/")
        self.assertEqual([body["purpose"] for _, body in self.posts], ["register"] * 3)

    def test_later_does_not_register(self):
        page = self.open(prompt=True)
        page.locator("#pk-suggest [data-later]").tap()
        page.locator("#pk-suggest").wait_for(state="hidden")
        page.reload()
        self.assertTrue(page.locator("#pk-suggest").is_hidden())
        self.assertEqual(self.posts, [])

    def test_dismiss_only_updates_the_reminder(self):
        page = self.open(prompt=True)
        page.locator("#pk-suggest [data-dismiss]").tap()
        page.locator("#pk-suggest").wait_for(state="hidden")
        self.assertEqual(self.posts, [("/access/dismiss", {})])

    def test_first_switch_tap_registers_without_naming_form(self):
        page = self.open()
        page.locator('#pk-toggle[role=switch][aria-checked=false]').tap()
        page.locator('#pk-toggle[aria-checked=true]').wait_for()
        self.assertEqual([path for path, _ in self.posts], ["/access/begin", "/access/finish"])
        self.assertFalse(page.locator("#pk-editor").is_visible())

    def test_cancel_pause_then_pause_and_resume_same_key(self):
        page = self.open(enrolled=True)
        page.locator('#pk-toggle[role=switch][aria-checked=true]').tap()
        page.locator("#pk-reauth [data-cancel]").tap()
        self.assertEqual(self.posts, [])
        for enabled in (False, True):
            page.locator("#pk-toggle").tap()
            page.fill("#pk-reauth input", "test-value")
            page.locator("#pk-reauth [type=submit]").tap()
            page.locator(f'#pk-toggle[aria-checked={str(enabled).lower()}]').wait_for()
            self.assertEqual(self.posts[-2][0], "/access/password")
            self.assertEqual(self.posts[-1], ("/access/passkey-mode", {"enabled": enabled}))
            self.assertEqual(page.locator("#pk-add").is_visible(), enabled)
            self.assertIn("Tablet", page.locator("#pk-key-list").inner_text())
        self.assertEqual(len(self.posts), 4)


@unittest.skipUnless(sync_playwright, "Browser tests require Playwright")
class MobilePasskeyPrompt(unittest.TestCase):
    def test_mobile_prompt_survives_unreliable_capability_and_storage_checks(self):
        html = """<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
            <link rel="stylesheet" href="/static/css/caliBlur.css">
            <link rel="stylesheet" href="/static/css/household-access.css">
            <div class="row-fluid text-center"><div class="alert alert-success" id="flash_success">登入成功</div></div>
        """ + screen("household_access.html", search_account=True, pk_suggest=True)
        with sync_playwright() as runner:
            browser = runner.webkit.launch()
            for probe, blocked in (("async () => true", False), ("async () => false", False),
                                   ("undefined", False), ("async () => true", True)):
                with self.subTest(probe=probe, blocked=blocked):
                    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
                    page.route("**/*", lambda route: serve_library(route, html))
                    page.add_init_script("PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable = " + probe)
                    if blocked:
                        page.add_init_script("Storage.prototype.getItem = () => {throw new DOMException('Denied')}")
                    page.goto("https://library.test/")
                    prompt = page.locator("#pk-suggest")
                    self.assertTrue(prompt.is_visible())
                    box = prompt.bounding_box()
                    self.assertLessEqual(box["y"] + box["height"],
                                         page.locator("#flash_success").bounding_box()["y"])
                    prompt.locator("[data-enroll]").tap(trial=True, timeout=1500)
                    prompt.locator("[data-later]").tap(timeout=1500)
                    self.assertTrue(prompt.is_hidden())
                    page.close()
            browser.close()
