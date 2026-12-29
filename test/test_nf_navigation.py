"""Isolated navigation probes against the real book list templates and scripts."""
import unittest
from urllib.parse import parse_qs, urlsplit

from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class LibraryNavigationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_list(self, view="grid", touch=False, order="new", show_random=False):
        page = self.browser.new_page(viewport={"width": 834 if touch else 1440, "height": 900}, has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        self.errors = []
        self.docs = []
        self.covers = []
        self.addCleanup(self.assertEqual, self.errors, [])
        page.on("pageerror", lambda error: self.errors.append(str(error)))

        def handle(route):
            url = urlsplit(route.request.url)
            if route.request.is_navigation_request():
                self.docs.append(url.path)
            if url.path.startswith("/cover/"):
                self.covers.append(url.path)
            if not url.path.startswith("/newest/"):
                return serve_library(route, "")
            n = int(url.path.rsplit("/", 1)[1]) if url.path.count("/") == 4 else 1
            params = {key: val[0] for key, val in parse_qs(url.query).items()}
            html = library_page(order=order, current=n, endpoint="web.books_list", params=params, show_random=show_random,
                                books=[(f"Page {n} Book {i}", "Writer") for i in range(60)])
            html = html.replace("/cover/", f"/cover/{n}/")
            route.fulfill(content_type="text/html", body=html)

        page.route("**/*", handle)
        if view == "list":
            page.add_init_script("localStorage.setItem('library.view.newest', 'list')")
        page.goto(SITE + "/newest/" + order + "/7/1")
        page.evaluate("""() => {
            window.originalToolbar = document.querySelector('.library-toolbar');
            history.replaceState({other: 42}, '');
        }""")
        return page

    def expect_page(self, page, n):
        page.wait_for_function("""n => {
            const pagers = document.querySelectorAll('.library-counter b');
            return pagers.length === 2 && [...pagers].every(b => b.innerText === n) &&
                !document.querySelector('.library-results[aria-busy]') &&
                document.querySelector('#row-grid .library-title-link').textContent.includes('Page ' + n + ' Book');
        }""", arg=str(n))
        self.assertEqual(urlsplit(page.url).path.split("/")[-1], str(n))
        self.assertTrue(page.evaluate("window.originalToolbar === document.querySelector('.library-toolbar')"))

    def test_back_forward_and_filters_restore_pane(self):
        page = self.open_list()
        pane = page.locator(".col-sm-10:has(.library-results)")
        expected = pane.evaluate("p => { p.scrollTop = 840; return p.scrollTop; }")
        self.assertGreater(expected, 0)
        page.locator(".library-bottom a[rel=next]").evaluate("a => a.click()")
        self.expect_page(page, 2)
        self.assertEqual(pane.evaluate("p => p.scrollTop"), 0)
        page.fill("[name=quick]", "Writer")
        page.wait_for_url("**/*quick=Writer*")
        page.wait_for_selector('.library-results[aria-busy]', state="detached")
        page.go_back()
        self.expect_page(page, 1)
        self.assertEqual(page.evaluate("history.state.other"), 42)
        self.assertEqual(pane.evaluate("p => p.scrollTop"), expected)
        self.assertEqual(page.input_value("[name=quick]"), "")
        page.go_forward()
        page.wait_for_function("document.querySelector('[name=quick]').value === 'Writer'")
        self.assertEqual(len(self.docs), 1)
        self.assertIn("quick=Writer", page.url)
        self.assertTrue(page.evaluate("window.originalToolbar === document.querySelector('.library-toolbar')"))

    def test_return_requests_the_restored_window_before_other_covers(self):
        page = self.open_list()
        # Keep the return in flight beyond the outgoing grid's speculative delay.
        def slow_return(route):
            page.wait_for_timeout(300)
            route.fallback()

        page.route("**/newest/new/7/1", slow_return, times=1)
        pane = page.locator(".col-sm-10:has(.library-results)")
        pane.evaluate("p => p.scrollTop = p.clientHeight * 3")
        page.locator(".library-toolbar a[rel=next]").evaluate("a => a.click()")
        self.expect_page(page, 2)
        # A restored image can hit the decoded image cache without a network request.
        page.evaluate("""() => {
            window.queued = [];
            new MutationObserver(records => {
                for (const {target} of records) {
                    if (target.matches('.library-cover img')) queued.push(target.getAttribute('src'));
                }
            }).observe(document.body, {subtree: true, attributeFilter: ['src']});
            history.back();
        }""")
        self.expect_page(page, 1)
        visible = pane.evaluate("""p => {
            const top = p.querySelector('.library-toolbar').getBoundingClientRect().bottom;
            const bottom = p.getBoundingClientRect().bottom;
            return [...p.querySelectorAll('.library-cover img')].filter(img => {
                const rect = img.getBoundingClientRect();
                return rect.bottom > top && rect.top < bottom;
            }).map(img => '/cover/1/' + img.closest('.book').dataset.bookId);
        }""")
        self.assertTrue(visible)
        page.wait_for_function("n => queued.length >= n", arg=len(visible))
        requests = page.evaluate("queued")
        self.assertCountEqual(requests[:len(visible)], visible)
        self.assertFalse(page.locator("#row-grid img").first.get_attribute("src"))

    def test_reload_after_paging_preserves_location_and_filters(self):
        page = self.open_list()
        page.locator(".library-toolbar a[rel=next]").click()
        self.expect_page(page, 2)
        page.fill("[name=quick]", "Writer")
        page.wait_for_url("**/*quick=Writer*")
        address = page.url
        page.reload()
        self.assertEqual(page.url, address)
        self.assertEqual(page.input_value("[name=quick]"), "Writer")
        self.assertEqual(len(self.docs), 2)

    def test_touch_jump_stays_text_only(self):
        page = self.open_list("list", touch=True)
        for n in [7, 13]:
            page.locator(".library-toolbar .library-jump").tap()
            field = page.locator("#library-page-number")
            field.fill(str(n))
            field.press("Enter")
            self.expect_page(page, n)
            self.assertTrue(page.locator("#books-table").is_visible())
            self.assertEqual(page.locator("#row-grid img[src]").count(), 0)
        self.assertFalse(self.covers)
        self.assertEqual(len(self.docs), 1)
        page.locator("#grid-button").tap()
        page.locator("#row-grid img").first.evaluate("img => img.decode()")
        self.assertTrue(self.covers)

    def test_missing_library_script_leaves_native_lazy_covers(self):
        page = self.open_list()
        page.route("**/static/js/library.js", lambda route: route.abort())
        page.reload()
        last = page.locator("#row-grid img").last
        self.assertEqual(last.get_attribute("loading"), "lazy")
        self.assertTrue(last.get_attribute("src"))
        last.scroll_into_view_if_needed()
        last.evaluate("img => img.decode()")

    def test_old_grid_until_ready_then_abort_stale_batch(self):
        page = self.open_list()
        # Abort cannot undo a body that has already arrived. Deliver those bodies out of order.
        page.evaluate("""() => {
            window.delayed = [];
            const text = Response.prototype.text;
            Response.prototype.text = async function () {
                const html = await text.call(this);
                if (['/newest/new/7/2', '/newest/new/7/3'].includes(new URL(this.url).pathname)) {
                    await new Promise(resolve => delayed.push(resolve));
                }
                return html;
            };
        }""")
        numbers = page.locator(".library-toolbar .library-numbers")
        for n in (2, 3):
            numbers.get_by_text(str(n), exact=True).evaluate("a => a.click()")
            page.wait_for_function("n => delayed.length === n - 1", arg=n)
            self.assertIn("Page 1 Book", page.locator("#row-grid .library-title-link").first.inner_text())
        numbers.get_by_text("4", exact=True).evaluate("a => a.click()")
        self.expect_page(page, 4)
        page.evaluate("() => { delayed.reverse().forEach(resolve => resolve()); }")
        self.expect_page(page, 4)
        page.locator(".library-peek").first.evaluate("b => b.click()")
        self.assertIn("Page 4 Book", page.inner_text("#library-preview-name"))
        self.assertEqual(len(self.docs), 1)

    def test_stalled_cover_does_not_block_the_page(self):
        page = self.open_list()
        pending = []
        page.route("**/cover/2/1", lambda route: pending.append(route))
        # Observe the next task after the response body, without a wall-clock
        # threshold that would make the test dependent on the CI runner.
        page.evaluate("""() => {
            const text = Response.prototype.text;
            Response.prototype.text = async function () {
                const html = await text.call(this);
                if (new URL(this.url).pathname === '/newest/new/7/2') {
                    setTimeout(() => {
                        const card = document.querySelector('#row-grid .library-title-link');
                        window.firstTitle = card.offsetWidth && card.textContent;
                    }, 0);
                }
                return html;
            };
        }""")
        with page.expect_request("**/cover/2/1"):
            page.locator(".library-toolbar a[rel=next]").evaluate("a => a.click()")
        self.expect_page(page, 2)
        page.wait_for_function("window.firstTitle !== undefined")
        self.assertIn("Page 2 Book", page.evaluate("window.firstTitle"))
        self.assertEqual(len(pending), 1)
        pending[0].abort()
        self.assertEqual(len(self.docs), 1)

    def test_sidebar_rows_are_inert_and_revalidated_before_reuse(self):
        page = self.open_list(show_random=True)
        self.assertEqual(page.locator(".discover.random-books").count(), 0)
        html = library_page(current=1, endpoint="web.books_list", show_random=True, books=[("Fresh", "Writer")])
        fragment = page.evaluate("""html => {
            const result = document.createElement("template");
            result.innerHTML = html;
            const doc = result.content;
            const marker = document.createElement("template");
            marker.id = "reuse-library-rows";
            doc.querySelector("#row-grid").replaceWith(marker);
            doc.querySelector("#row-list").remove();
            return result.innerHTML;
        }""", html)
        requests = []

        def reply(route):
            if route.request.is_navigation_request():
                return route.fulfill(content_type="text/html", body=(
                    "<!doctype html><style>@view-transition { navigation: auto; }</style><p>Sign in</p>"))
            requests.append(route.request.headers.get("x-library-rows"))
            body = html if len(requests) == 1 else fragment
            if len(requests) == 3:
                body = body.replace('data-account="1"', 'data-account="2"')
            route.fulfill(content_type="text/html", headers={"X-Library-Rows": "verified"}, body=body)

        page.route("**/newest/*/1", reply)
        page.locator("#nav_new > a").click()
        title = page.locator("#row-grid .library-title-link").first
        page.wait_for_function("document.querySelector('#row-grid .library-title-link').textContent === 'Fresh'")
        title.evaluate("el => el.textContent = 'Changed in live grid'")
        page.locator("#nav_recent > a").click()
        page.wait_for_function("document.querySelector('#row-grid .library-title-link').textContent === 'Fresh'")
        self.assertEqual(requests, ["initial", "verified"])
        with page.expect_navigation():
            page.locator("#nav_new > a").click()
        self.assertEqual(page.locator("body").inner_text(), "Sign in")

    def test_mismatched_account_falls_back_to_full_navigation(self):
        page = self.open_list()

        def swapped(route):
            if route.request.is_navigation_request():
                return route.fallback()
            route.fulfill(content_type="text/html", body=library_page(
                current=2, endpoint="web.books_list", account=99))

        page.route("**/newest/new/7/2?*", swapped)
        with page.expect_navigation():
            page.locator(".library-toolbar a[rel=next]").click()
        self.assertEqual(len(self.docs), 2)

    def test_random_order_keeps_native_navigation(self):
        page = self.open_list(order="random")
        with page.expect_navigation():
            page.locator(".library-toolbar a[rel=next]").click()
        self.assertEqual(len(self.docs), 2)
