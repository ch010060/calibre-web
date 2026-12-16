"""Cross-collection navigation using real Calibre-Web templates and synthetic books."""
import re
import unittest
from urllib.parse import parse_qsl, urlsplit

if __package__:
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class CollectionNavigationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open(self, path="/newest/new/7", touch=False):
        self.docs = []
        errors = []
        saved_orders = {"author": "new"}
        self.account = 1
        self.page = page = self.browser.new_page(viewport={"width": 834 if touch else 1440, "height": 900},
                                                 has_touch=touch)
        self.addCleanup(self.assertEqual, errors, [])
        self.addCleanup(page.close)
        page.set_default_timeout(4500)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def respond(route):
            url = urlsplit(route.request.url)
            if route.request.is_navigation_request():
                self.docs.append(url.path)
            if url.path == "/web.personal_shelves_api":
                return route.fulfill(json=dict(favorite=[], later=[], reading=[], custom=[], pins=[]))
            if url.path in ("/author", "/category"):
                section = "authorlist" if url.path == "/author" else "catlist"
                return route.fulfill(content_type="text/html", body=library_page(section=section, order=1))
            match = re.fullmatch(r"/([a-z-]+)/([a-z]+)/([0-9]+)(?:/([0-9]+))?/?", url.path)
            if not match:
                return serve_library(route, "")
            section, order, key, number = match.groups()
            replay = route.request.headers.get("x-library-restore-order")
            if replay:
                order = replay
            elif order == "stored":
                order = saved_orders.get(section, "new")
            else:
                saved_orders[section] = order
            title = f"{section} {key}"
            marker = f"{title} {order} p{number or 1}"
            html = library_page(section=section, order=order, current=int(number or 1), title=title,
                                account=self.account, admin=self.account == 1, collection_id=int(key),
                                endpoint="web.books_list",
                                params=dict(parse_qsl(url.query)),
                                books=[(f"{marker} book {i}", f"Writer {i}") for i in range(1, 17)])
            route.fulfill(content_type="text/html", body=html)

        page.route("**/*", respond)
        page.goto(SITE + path)
        page.evaluate("window.initialNav = document.querySelector('#library-nav')")
        return page

    def check(self, section, key, order="new", number=1, view="grid"):
        page = self.page
        heading = f"{section} {key}"
        page.wait_for_function("""marker =>
            !document.querySelector('.library-results[aria-busy]') &&
            document.querySelector('#row-grid .library-title-link')?.textContent.includes(marker)
        """, arg=f"{heading} {order} p{number}")
        self.assertEqual(len(self.docs), 1)
        self.assertTrue(page.evaluate("window.initialNav && window.initialNav === document.querySelector('#library-nav')"))
        self.assertEqual(page.inner_text(".library-title h2"), heading)
        self.assertIn(heading, page.title())
        self.assertTrue(page.locator(f"body.{section} .library-toolbar[data-collection='{section}']").is_visible())
        self.assertTrue(page.locator(f"#row-{view}").is_visible())
        self.assertEqual(page.get_attribute("#library-filter", "action"), f"/{section}/{order}/{key}")
        self.assertEqual(page.get_attribute(".smart-save", "data-smart-save"), section)
        self.assertEqual(page.get_attribute(".smart-save", "data-key"), str(key))
        self.assertEqual(page.get_attribute(".smart-save", "data-order"), order)
        self.assertEqual(page.locator(".library-counter b").all_text_contents(), [str(number)] * 2)
        if view == "list":
            self.assertEqual(page.locator("#row-grid img[src]").count(), 0)

    def test_direct_directory_restores_initial_and_display_name(self):
        page = self.open("/author")
        page.locator(".char").last.click()
        page.locator("#sort_name").click()
        self.assertEqual(page.locator("#list a:visible").all_text_contents(), ["B3", "B4"])
        page.locator("#list a:visible").first.click()
        self.check("author", 3, view="list")
        page.go_back()
        page.wait_for_selector("#sort_name.active")
        self.assertEqual(page.locator("#list a:visible").all_text_contents(), ["B3", "B4"])
        page.locator("#all").click()
        self.assertEqual(page.locator("#list a:visible").count(), 4)
        self.assertEqual(page.locator("#asc").count(), 1)
        page.locator("#list a").first.click()
        self.check("author", 1, view="list")

    def test_author_filter_sort_and_history(self):
        page = self.open()
        page.locator("#row-grid .library-credits a").first.click()
        self.check("author", 1, view="list")
        self.assertEqual(page.locator("#nav_author [aria-current=page]").count(), 1)
        self.assertFalse(page.locator("#random").count())
        page.fill("#library-filter [name=quick]", "Writer")
        page.wait_for_url("**/*quick=Writer*")
        self.assertEqual(urlsplit(page.url).path, "/author/new/1")
        page.locator("#books-table thead a").first.click()
        self.check("author", 1, "abc", view="list")
        self.assertIn("quick=Writer", page.url)
        self.assertEqual(page.locator("#asc").get_attribute("aria-current"), "true")
        self.assertEqual(page.locator("#books-table thead th").first.get_attribute("aria-sort"), "ascending")
        page.go_back()
        self.check("author", 1, view="list")
        self.assertEqual(page.input_value("[name=quick]"), "Writer")
        page.go_back()
        self.check("newest", 7)
        self.assertEqual(page.input_value("[name=quick]"), "")
        self.assertTrue(page.locator("#random").is_visible())
        page.go_forward()
        self.check("author", 1, view="list")
        page.go_forward()
        self.check("author", 1, "abc", view="list")

    def test_switch_author_in_same_collection(self):
        page = self.open("/author/new/1")
        page.locator("#books-table tbody td a[href='/author/stored/2']").first.click()
        self.check("author", 2, view="list")
        page.locator(".library-toolbar a[rel=next]").click()
        self.check("author", 2, number=2, view="list")
        page.go_back()
        self.check("author", 2, view="list")
        page.go_back()
        self.check("author", 1, view="list")

    def test_touch_sidebar_closes_when_switching_shelves(self):
        page = self.open(touch=True)
        page.locator("#gallery-navigation-toggle").tap()
        shelf = page.locator("#nav_later > a")
        if not shelf.is_visible():
            page.locator("[data-group=personal] > summary").tap()
        shelf.tap()
        self.check("personal-later", 1, view="list")
        self.assertFalse(page.locator("#gallery-navigation").is_visible())
        self.assertEqual(page.locator("#nav_later [aria-current=page]").count(), 1)

    def test_touch_category_paging_then_sort(self):
        page = self.open("/category/new/9", touch=True)
        page.locator(".library-toolbar a[rel=next]").tap()
        self.check("category", 9, number=2)
        page.locator(".library-sort summary").tap()
        page.locator(".library-sort #old").tap()
        self.check("category", 9, "old")
        self.assertFalse(page.locator(".library-sort[open]").count())
        self.assertEqual(page.get_attribute("#old", "aria-current"), "true")
        page.locator(".library-toolbar a[rel=next]").tap()
        self.check("category", 9, "old", number=2)

    def test_personal_shelf_switch_and_sort(self):
        page = self.open("/personal-favorite/new/1")
        page.locator("#nav_later a").click()
        self.check("personal-later", 1, view="list")
        self.assertEqual(page.get_attribute("#nav_later a", "aria-current"), "page")
        self.assertIsNone(page.get_attribute("#nav_favorite a", "aria-current"))
        page.locator(".library-sort summary").click()
        page.locator(".library-sort #old").click()
        self.check("personal-later", 1, "old", view="list")
        # The original /stored/ URL now defaults to "old" unless history restores "new".
        page.go_back()
        self.check("personal-later", 1, view="list")
        page.go_forward()
        self.check("personal-later", 1, "old", view="list")
        page.locator("#nav_favorite a").click()
        self.check("personal-favorite", 1)
        page.locator(".library-jacket").first.hover()
        page.locator(".library-peek").first.click()
        self.assertIn("personal-favorite 1", page.inner_text("#library-preview-name"))

    def test_account_change_uses_native_navigation(self):
        page = self.open()
        self.assertEqual(page.locator("#top_admin").count(), 1)
        self.account = 2
        with page.expect_navigation():
            page.locator("#row-grid .library-credits a").first.click()
        self.assertEqual(self.docs, ["/newest/new/7", "/author/stored/1"])
        self.assertEqual(page.get_attribute("#cover-editor", "data-account"), "2")
        self.assertEqual(page.locator("#top_admin").count(), 0)

    def test_superseded_author_does_not_create_history_entry(self):
        page = self.open()
        held = []
        page.route("**/author/stored/1", lambda route: held.append(route))
        links = page.locator("#row-grid .library-credits a")
        with page.expect_request("**/author/stored/1"):
            links.first.click()
        links.nth(1).click()
        self.check("author", 2, view="list")
        held[0].fallback()
        page.go_back()
        self.check("newest", 7)
        page.go_forward()
        self.check("author", 2, view="list")

    def test_random_sort_uses_native_navigation(self):
        page = self.open("/category/new/9")
        with page.expect_navigation():
            page.locator("#random").click()
        self.assertEqual(self.docs, ["/category/new/9", "/category/random/9"])
