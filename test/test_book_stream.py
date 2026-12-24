"""Continuous grids use the production templates with disjoint page IDs."""
import unittest
from urllib.parse import urlsplit

from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class BookStreamTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_grid(self, phone=False, short=False):
        options = dict(viewport={"width": 1440, "height": 900})
        if phone:
            options.update(viewport={"width": 390, "height": 844}, user_agent="iPhone", has_touch=True)
        page = self.browser.new_page(**options)
        self.addCleanup(page.close)
        page.set_default_timeout(4500)
        errors = []
        self.addCleanup(self.assertEqual, errors, [])
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        self.calls = []
        self.invalid = False

        def handle(route):
            req = route.request
            path = urlsplit(req.url).path
            if path.startswith("/book/"):
                return route.fulfill(content_type="text/html", body=(
                    "<!doctype html><style>@view-transition { navigation: auto; }</style><p>Gallery</p>"))
            if not path.startswith("/newest/"):
                return serve_library(route, "")
            n = int(path.split("/")[-1])
            bg = req.headers.get("x-library-prefetch")
            if bg == "covers":
                return route.fulfill(json={})
            self.calls.append((n, bg))
            body = library_page(current=n, total=3118, endpoint="web.books_list", metadata=True,
                                account=2 if self.invalid else 1, offset=(n-1)*60,
                                books=[(f"Book {i}", "Writer") for i in range(1 if short else 60)])
            route.fulfill(content_type="text/html", body=body)
        page.route("**/*", handle)
        page.goto(SITE + "/newest/new/7/1")
        self.page = page
        self.pane = page.locator(".col-sm-10:has(.library-results)")
        page.wait_for_selector("#row-grid[data-stream-next]")
        return page

    def jump(self, n):
        self.page.locator(".library-toolbar .library-jump").click()
        self.page.fill("#library-page-number", str(n))
        self.page.press("#library-page-number", "Enter")
        self.page.wait_for_selector(f'.library-toolbar [data-page="{n}"]')
        self.page.wait_for_selector("#row-grid[data-stream-next]")

    def advance(self, n):
        self.pane.evaluate("p => p.scrollTop = p.scrollHeight")
        self.page.wait_for_selector(f'#row-grid [data-book-id="{n*60}"]', state="attached")

    def test_deep_jump_scroll_reverse_and_return(self):
        page = self.open_grid()
        baseline = page.evaluate("history.length")
        self.jump(30)
        self.assertTrue(page.locator("#library-feedback span").first.is_hidden())
        self.assertEqual(self.calls, [(1, None), (30, None)])
        for n in range(31, 37):
            self.advance(n)
            self.assertLessEqual(page.locator("#row-grid .book").count(), 300)
        page.locator('#row-grid [data-book-id="2120"]').evaluate("b => b.scrollIntoView({block:'center'})")
        page.wait_for_url("**/36?*")
        self.assertIn("/37?", page.get_attribute("#row-grid", "data-stream-next"))
        book = page.locator('#row-grid [data-book-id="2120"]')
        y = book.bounding_box()["y"]
        self.jump(46)
        page.go_back()
        page.wait_for_selector('.library-toolbar [data-page="36"]')
        self.assertAlmostEqual(book.bounding_box()["y"], y, delta=2)
        self.pane.evaluate("p => p.scrollTop = 0")
        page.wait_for_selector('#row-grid [data-book-id="2100"]', state="attached")
        self.assertEqual(self.calls[-1], (35, "page"))
        self.assertEqual(page.evaluate("history.length"), baseline + 2)

    def test_downward_gesture_without_overflow(self):
        page = self.open_grid(short=True)
        self.assertTrue(self.pane.evaluate("p => p.scrollHeight <= p.clientHeight"))
        self.assertEqual(self.calls, [(1, None)])
        self.pane.evaluate("p => p.dispatchEvent(new WheelEvent('wheel',{deltaY:50}))")
        page.wait_for_selector('#row-grid [data-book-id="61"]')
        self.pane.evaluate("""p => {
            for (const [type, clientY] of [['touchstart',150],['touchmove',90]]) {
                const e = new Event(type);
                e.touches = [{clientY}];
                p.dispatchEvent(e);
            }
        }""")
        page.wait_for_selector('#row-grid [data-book-id="121"]')
        self.assertEqual(self.calls[-2:], [(2, "page"), (3, "page")])
        for n in range(4, 8):
            self.pane.evaluate("p => p.dispatchEvent(new WheelEvent('wheel',{deltaY:50}))")
            page.wait_for_selector(f'#row-grid [data-book-id="{(n-1)*60+1}"]')
        self.assertEqual(page.locator("#row-grid .book").count(), 5)

    def test_phone_limit_and_view_change(self):
        page = self.open_grid(phone=True)
        for n in range(2, 6):
            self.advance(n)
        self.assertEqual(page.locator("#row-grid .book").count(), 180)
        page.wait_for_selector(".stream-floating:not(.stream-away)")
        rect = page.locator(".stream-floating").bounding_box()
        self.assertTrue(0 < rect["y"] < 844 - rect["height"], rect)
        page.locator(".stream-floating .library-jump").click()
        self.assertEqual(page.input_value("#library-page-number"), "4")
        page.keyboard.press("Escape")
        page.locator("#list-button").evaluate("b => b.click()")
        self.assertEqual(page.locator("#row-grid .book").count(), 60)
        self.assertEqual(page.locator("#books-table tbody tr").count(), 60)

    def test_account_mismatch_retries_and_opt_out(self):
        page = self.open_grid()
        self.invalid = True
        self.pane.evaluate("p => p.scrollTop = p.scrollHeight")
        page.wait_for_selector(".stream-retry")
        self.assertEqual(page.locator("#row-grid .book").count(), 60)
        self.invalid = False
        page.click(".stream-retry")
        page.wait_for_selector('#row-grid [data-book-id="120"]')
        page.evaluate("""document.documentElement.dataset.continuous = '0';
            window.dispatchEvent(new CustomEvent('library-continuous', {detail:false}))""")
        self.assertEqual(page.locator("#row-grid .book").count(), 60)
        self.assertEqual(page.locator("#row-grid[data-stream-next]").count(), 0)

    def test_native_return_keeps_visible_book_and_tail(self):
        page = self.open_grid()
        self.advance(2)
        self.advance(3)
        card = page.locator('#row-grid [data-book-id="105"]')
        card.evaluate("b => b.scrollIntoView({block:'center'})")
        page.wait_for_url("**/2?*")
        y = card.bounding_box()["y"]
        card.locator(".library-cover").click()
        page.wait_for_url("**/book/105")
        launch = page.evaluate("JSON.parse(sessionStorage.getItem('comic-source-launch'))")
        self.assertEqual(launch["ids"], list(range(1, 181)))
        self.assertIn("/4?", launch["next"])
        page.go_back()
        card.wait_for()
        self.assertAlmostEqual(card.bounding_box()["y"], y, delta=2)
