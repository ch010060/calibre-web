"""Replay persisted pageshow with the actual page templates and synthetic account data."""

import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_favorite_gallery_ui import gallery_page
    from .test_shelf_center_ui import SITE, center_page, serve_library, sync_playwright
else:
    from test_favorite_gallery_ui import gallery_page
    from test_shelf_center_ui import SITE, center_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ReturnStateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_page(self, gallery=False):
        self.owner = 1
        self.count = 1
        self.title = "City"
        self.page = page = self.browser.new_page()
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])
        self.addCleanup(page.close)

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                if gallery:
                    html = gallery_page([dict(id=1, book=1, page=1, title=self.title, author="River",
                                             wide=False, reader="/read", thumb="/cover/1", gallery="/book/1")])
                else:
                    html = center_page([dict(id=1, name=self.title, kind="manual", url="/shelf/1",
                                             summary="", home=False, pinned=False)])
                html = html.replace('data-owner="1"', f'data-owner="{self.owner}"')
                if route.request.resource_type == "fetch":
                    html = html.replace('data-csrf="test"', 'data-csrf="refreshed"')
                return route.fulfill(body=html, content_type="text/html")
            if path == "/preview":
                return route.fulfill(json=dict(count=self.count, covers=["/cover/1"] if self.count else []))
            if path == "/web.smart_options":
                return route.fulfill(body=center_page([], editor=True), content_type="text/html")
            if path == "/web.shelf_preview":
                return route.fulfill(json=dict(count=1, summary="River", covers=[]))
            if path == "/web.personal_shelves_api":
                return route.fulfill(json=dict(favorite=[], later=[], reading=[], custom=[]))
            return serve_library(route, "")

        page.route("**/*", serve)
        page.goto(SITE)
        page.wait_for_selector(".fg-picture img" if gallery else ".sc-stack img")

    def restore(self):
        with self.page.expect_response(lambda r: r.request.resource_type == "fetch" and urlsplit(r.url).path == "/"):
            self.page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))")

    def test_gallery_preserves_images_and_revalidates_owner(self):
        self.open_page(gallery=True)
        self.page.fill("#fg-search", "River")
        self.page.evaluate("window.original = document.querySelector('.fg-picture img')")
        self.restore()
        self.page.wait_for_selector('#favorite-gallery[data-csrf="refreshed"]')
        self.assertEqual(self.page.locator('meta[name=personal-shelves-url]').get_attribute('data-csrf'), 'refreshed')
        self.assertTrue(self.page.evaluate("window.original === document.querySelector('.fg-picture img')"))
        self.title = "Harbor"
        self.restore()
        self.page.wait_for_selector("#fg-results strong:text('Harbor')")
        self.assertEqual(self.page.input_value("#fg-search"), "River")
        self.owner = 2
        self.restore()
        self.page.wait_for_selector('#favorite-gallery[data-owner="2"] .fg-picture')
        self.assertEqual(self.page.input_value("#fg-search"), "")

    def test_restored_smart_shelf_uses_refreshed_token(self):
        self.open_page()
        self.restore()
        self.page.wait_for_selector('#shelf-center[data-csrf="refreshed"]')
        self.page.click("#sc-create")
        self.page.click("#sc-new-smart")
        with self.page.expect_request("**/web.shelf_preview") as preview:
            self.page.fill("#smart-editor [name=quick]", "River")
        self.assertEqual(preview.value.headers["x-csrftoken"], "refreshed")

    def test_shelf_updates_counts_and_loses_no_draft(self):
        self.open_page()
        self.page.evaluate("window.original = document.querySelector('.sc-stack img')")
        self.count = 3
        self.restore()
        self.page.wait_for_selector(".sc-count:text('3 本')")
        self.assertTrue(self.page.evaluate("window.original === document.querySelector('.sc-stack img')"))
        self.count = 0
        self.restore()
        self.page.wait_for_selector(".sc-count:text('0 本')")
        self.assertEqual(self.page.locator(".sc-stack img").count(), 0)
        self.page.click("[data-manage]")
        self.page.click("[data-op=rename]")
        self.page.fill("#sc-editor input", "Draft")
        self.title = "Harbor"
        self.restore()
        self.assertEqual(self.page.input_value("#sc-editor input"), "Draft")
        self.page.click("#sc-editor [data-close]")
        self.page.wait_for_selector(".sc-card h2:text('Harbor')")
        self.page.wait_for_load_state()
        self.owner = 2
        self.restore()
        self.page.wait_for_selector('#shelf-center[data-owner="2"] .sc-card')
