"""Exercise the personal shelf controls using only isolated browser fixtures."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_gallery_toolbar import book_page
    from .test_library_controls import library_page, serve_library, SITE, sync_playwright
else:
    from test_gallery_toolbar import book_page
    from test_library_controls import library_page, serve_library, SITE, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class PersonalActionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open(self, html, touch=False):
        page = self.browser.new_page(viewport={"width": 834 if touch else 1440, "height": 990}, has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(3500)
        self.state = {"favorite": [], "later": [1], "reading": [], "custom": []}
        self.changes = []

        def serve(route):
            if urlsplit(route.request.url).path == "/web.personal_shelves_api":
                if route.request.method == "POST":
                    update = route.request.post_data_json
                    self.changes.append(update)
                    books = self.state[update["kind"]]
                    if update["active"]:
                        books.append(update["id"])
                    else:
                        books.remove(update["id"])
                return route.fulfill(json=self.state)
            return serve_library(route, html() if callable(html) else html)

        page.route("**/*", serve)
        page.goto(SITE)
        page.wait_for_function("window.PersonalShelves?.get()")
        return page

    def test_grid_and_list_share_flags_and_support_undo(self):
        page = self.open(library_page(total=3, current=1))
        cover = page.locator(".library-jacket").first
        cover.hover()
        cover.locator('[data-personal-kind="favorite"]').click()
        page.locator(".ps-notice button").wait_for()
        page.locator("#list-button").click()
        first = page.locator("#books-table tbody tr").first
        self.assertEqual(first.locator('.ps-toggle[aria-pressed="true"]').count(), 2)
        page.locator(".ps-notice button").click()
        first.locator('[data-personal-kind="favorite"][aria-pressed="false"]').wait_for()
        self.assertEqual(self.changes, [
            {"id": 1, "kind": "favorite", "active": True},
            {"id": 1, "kind": "favorite", "active": False}
        ])

    def test_restore_coalesces_only_paired_reads(self):
        page = self.open(library_page(total=3, current=1, account=7))
        calls = []
        page.on("request", lambda req: calls.append((req.method, req.headers.get("x-library-account")))
                if urlsplit(req.url).path == "/web.personal_shelves_api" else None)
        self.state["later"] = []
        page.evaluate("""() => {
            document.dispatchEvent(new Event('visibilitychange'));
            window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
        }""")
        page.wait_for_function("PersonalShelves.get().later.length === 0")
        page.evaluate("PersonalShelves.set(1, 'favorite', true)")
        self.state["later"] = [2]
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("PersonalShelves.get().later.includes(2)")
        self.assertEqual(calls, [("GET", "7"), ("POST", "7"), ("GET", "7")])
        self.assertEqual(self.state["favorite"], [1])

    def test_touch_preview_and_shelf_removal(self):
        pages = [library_page(section="personal-later", total=i, current=1) for i in (0, 1)]
        page = self.open(lambda: pages[len(self.state["later"])], touch=True)
        self.assertTrue(page.locator("#books-table").is_visible())
        page.locator("#grid-button").tap()
        page.locator(".library-peek").tap()
        page.locator('#library-preview [data-personal-kind="later"]').tap()
        page.locator(".library-jacket").wait_for(state="detached")
        page.locator(".ps-notice button").tap()
        page.locator(".library-jacket").wait_for()
        self.assertEqual(self.state["later"], [1])
        restored = page.locator('.library-jacket [data-personal-kind="later"]')
        self.assertEqual(restored.get_attribute("aria-pressed"), "true")
        page.locator("#list-button").tap()
        page.locator('#row-list [data-personal-kind="favorite"]').tap()
        page.wait_for_function("PersonalShelves.get().favorite.includes(1)")

    def test_private_custom_selection(self):
        html = library_page(total=1, current=1, metadata=True).replace("/shelf.add_to_shelf", "/shelf/add/1/0")
        page = self.open(html)
        self.state["custom"] = [{"id": 1, "count": 0}]
        page.evaluate("PersonalShelves.refresh()")
        page.route("**/shelf/add/**", lambda route: route.fulfill(status=204))
        page.locator(".library-jacket").hover()
        page.locator(".library-peek").click()
        with page.expect_request("**/shelf/add/1/1") as response:
            page.locator("#library-preview .ps-custom").select_option(index=1)
        self.assertEqual(response.value.method, "POST")
        self.assertEqual(response.value.headers["x-requested-with"], "XMLHttpRequest")
        self.assertEqual(self.changes, [])

    def test_gallery_quick_actions_do_not_use_custom_shelves(self):
        html = book_page(["cbz"], thumbnails=True).replace("<body", """
            <meta name="personal-shelves-url" content="/web.personal_shelves_api" data-zh="1">
            <link rel="stylesheet" href="/static/css/personal-shelves.css">
            <script defer src="/static/js/personal-shelves.js"></script>
            <body""")
        page = self.open(html, touch=True)
        page.locator('#gallery-toolbar [data-personal-kind="later"]').tap()
        page.locator(".ps-notice button").wait_for()
        self.assertEqual(self.changes, [{"id": 7, "kind": "later", "active": True}])
        self.assertTrue(page.locator("#readbtn").is_visible())
        self.assertTrue(page.locator("#add-to-shelf").is_visible())
