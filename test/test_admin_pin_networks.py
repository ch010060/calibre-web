"""Exercise PIN network settings using the dashboard and the real verification dialog."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_admin_dashboard import dashboard_page, serve_dashboard, sync_playwright
else:
    from test_admin_dashboard import dashboard_page, serve_dashboard, sync_playwright


class PinNetworksTemplateTest(unittest.TestCase):
    def test_only_render_on_enabled_admin_page(self):
        self.assertNotIn("ad-pin-networks", dashboard_page())
        self.assertIn("ad-pin-networks", dashboard_page(pk_enabled=True, pk_base="/access"))


@unittest.skipUnless(sync_playwright, "Browser tests require Playwright")
class PinNetworksUITest(unittest.TestCase):
    def test_edit_networks(self):
        html = dashboard_page(pk_enabled=True, pk_base="/access")
        attempts = []
        errors = []
        saved = ["10.0.0.0/24"]

        def handle(route):
            req = route.request
            path = urlsplit(req.url).path
            if path == "/access/password":
                return route.fulfill(json=dict(ok=True))
            if path != "/access/pin-networks":
                return serve_dashboard(route, html)
            if req.method == "GET":
                return route.fulfill(json=dict(networks=saved, recent=True))
            networks = req.post_data_json["networks"]
            attempts.append((req.headers.get("x-csrftoken"), networks))
            if "bad" in networks:
                return route.fulfill(status=400, json=dict(error="invalid"))
            if len(attempts) in (2, 3):
                return route.fulfill(status=403, json=dict(error="reauth_required"))
            saved[:] = networks
            return route.fulfill(json=dict(networks=saved))

        with sync_playwright() as runner:
            browser = runner.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport=dict(width=390, height=800), has_touch=True, service_workers="block")
            page.set_default_timeout(4000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", handle)
            page.goto("https://library.test/")
            page.locator('.ad-nav a[href="#accounts"]').tap()
            form = page.locator("#ad-pin-networks")
            field = form.locator("textarea")
            button = form.locator("button[type=submit]")
            page.wait_for_function("document.querySelector('#ad-pin-networks textarea').value === '10.0.0.0/24'")
            self.assertTrue(form.evaluate("node => node.scrollWidth <= node.clientWidth"))
            field.fill("bad")
            button.tap()
            form.locator('[aria-invalid="true"]').wait_for()
            self.assertEqual(field.input_value(), "bad")
            field.fill(" 10.1.0.0/24, 10.2.0.0/24\n\n")
            button.tap()
            page.locator("#pk-reauth [data-cancel]").tap()
            form.get_by_text("尚未儲存", exact=False).wait_for()
            self.assertEqual(saved, ["10.0.0.0/24"])
            button.tap()
            page.locator("#pk-reauth input").fill("example")
            page.locator("#pk-reauth button[type=submit]").tap()
            form.get_by_text("已儲存", exact=False).wait_for()
            self.assertEqual(field.input_value(), "10.1.0.0/24\n10.2.0.0/24")
            self.assertEqual(attempts, [("csrf", ["bad"])] + [("csrf", saved)] * 3)
            field.fill("")
            button.tap()
            form.get_by_text("已停用", exact=False).wait_for()
            self.assertEqual(saved, [])
            self.assertEqual(errors, [])
            browser.close()
