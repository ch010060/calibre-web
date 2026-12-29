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

    def open_grid(self, phone=False, short=False, section="newest", tablet=False):
        options = dict(viewport={"width": 1440, "height": 900})
        if phone:
            options.update(viewport={"width": 390, "height": 844}, user_agent="iPhone", has_touch=True)
        elif tablet:
            options.update(viewport={"width": 834, "height": 1194}, user_agent="iPad", has_touch=True)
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
            if not path.startswith("/" + section + "/"):
                return serve_library(route, "")
            n = int(path.split("/")[-1])
            bg = req.headers.get("x-library-prefetch")
            if bg == "covers":
                return route.fulfill(json={})
            self.calls.append((n, bg))
            body = library_page(current=n, total=3118, endpoint="web.books_list", metadata=True, section=section,
                                rank="saved" if section == "search" else None, relevance=section == "search",
                                account=2 if self.invalid else 1, offset=(n-1)*60,
                                books=[(f"Book {i}", "Writer") for i in range(1 if short else 60)])
            route.fulfill(content_type="text/html", body=body)
        page.route("**/*", handle)
        page.goto(SITE + "/" + section + "/new/7/1")
        self.page = page
        self.pane = page.locator(".col-sm-10:has(#row-grid)")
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

    def wait_for_covers(self, direction):
        # Measure the actual covers, including the clipped row at the far edge.
        self.page.wait_for_function("""direction => {
            const grid = document.querySelector('#row-grid'), pane = grid.closest('.col-sm-10');
            const top = Math.max(pane.getBoundingClientRect().top,
                document.querySelector('.library-toolbar').getBoundingClientRect().bottom);
            const bottom = pane.getBoundingClientRect().bottom;
            const delta = pane.clientHeight * direction;
            const windowImages = [...grid.querySelectorAll('.library-cover img')].filter(img => {
                const rect = img.getBoundingClientRect();
                return rect.bottom > top + delta && rect.top < bottom + delta;
            });
            return windowImages.length && windowImages.every(img => img.naturalWidth);
        }""", arg=direction)

    def test_ranked_search_limits_preload_and_reverses_after_a_jump(self):
        page = self.open_grid(section="search")
        self.wait_for_covers(1)
        self.assertFalse(page.locator("#row-grid img").last.get_attribute("src"))
        self.pane.evaluate("""async p => {
            p.scrollTop = p.clientHeight * 4.5;
            await new Promise(requestAnimationFrame);
            p.scrollTop = p.clientHeight * 3;
        }""")
        self.wait_for_covers(0)
        self.wait_for_covers(-1)
        self.assertFalse(page.locator("#row-grid img").last.get_attribute("src"))
        self.advance(2)
        self.wait_for_covers(1)
        self.assertFalse(page.locator("#row-grid img").last.get_attribute("src"))

    def test_first_row_and_fast_landing_take_priority(self):
        page = self.open_grid(phone=True)
        # Include part of the second row even with the full mobile toolbar.
        page.set_viewport_size({"width": 390, "height": 1040})
        self.wait_for_covers(0)
        result = self.pane.evaluate("""async pane => {
            const grid = pane.querySelector('#row-grid');
            const columns = getComputedStyle(grid).gridTemplateColumns.split(' ').length;
            const priority = [...grid.querySelectorAll('.library-cover img')].slice(0, columns + 2)
                .map(img => img.fetchPriority);
            pane.scrollTop = pane.clientHeight * 3;
            // A swipe before the deferred controller arrives must leave distant covers untouched.
            const started = () => grid.querySelectorAll('.library-cover img[src]').length;
            const before = started();
            nativeLibraryCovers(new Event("scroll"));
            const untouched = started() === before;
            clearTimeout(nativeLibraryCovers.settle);
            await new Promise(requestAnimationFrame);
            await new Promise(requestAnimationFrame);
            const top = Math.max(pane.getBoundingClientRect().top,
                document.querySelector('.library-toolbar').getBoundingClientRect().bottom);
            const visible = [...grid.querySelectorAll('.library-cover img')].filter(img => {
                const rect = img.getBoundingClientRect();
                return rect.bottom > top && rect.top < innerHeight;
            });
            return [priority, columns, visible.filter(img => img.hasAttribute('src')).length, untouched,
                visible[0].fetchPriority];
        }""")
        priority, columns, started, untouched, landing_priority = result
        self.assertTrue(untouched)
        self.assertEqual(landing_priority, "low")
        self.assertEqual(priority, ["high"] * (columns + 1) + ["low"])
        self.assertEqual(started, columns)
        self.wait_for_covers(0)

    def test_overlapping_scroll_promotes_every_visible_row_before_settling(self):
        self.open_grid()
        self.wait_for_covers(0)
        promoted = self.pane.evaluate("""async pane => {
            const top = pane.querySelector('.library-toolbar').getBoundingClientRect().bottom;
            pane.scrollTop += Math.floor(pane.clientHeight * 0.45);
            await new Promise(requestAnimationFrame);
            await new Promise(requestAnimationFrame);
            return [...pane.querySelectorAll('#row-grid .library-cover img')].filter(img => {
                const rect = img.getBoundingClientRect();
                return rect.bottom > top && rect.top < innerHeight;
            }).map(img => img.loading);
        }""")
        self.assertTrue(promoted)
        self.assertEqual(set(promoted), {"eager"})

    def test_small_reversal_extends_active_fling_only(self):
        page = self.open_grid(phone=True)
        self.wait_for_covers(0)
        timers = self.pane.evaluate("""pane => {
            const start = window.bookStream;
            let extend;
            window.bookStream = options => {
                extend = options.onExtend;
                return start(options);
            };
            window.dispatchEvent(new Event("library-continuous"));
            window.bookStream = start;
            const original = window.setTimeout;
            let armed = 0;
            window.setTimeout = (fn, delay, ...args) => {
                if (delay === 150) armed++;
                return original(fn, delay, ...args);
            };
            try {
                return [20, pane.clientHeight, -20, 0, -20].map(delta => {
                    if (delta) {
                        pane.scrollTop += delta;
                        pane.dispatchEvent(new Event("scroll"));
                    } else {
                        extend(false);
                    }
                    return armed;
                });
            } finally {
                window.setTimeout = original;
            }
        }""")
        self.assertEqual(timers, [0, 1, 2, 3, 4])

    def test_speculative_covers_leave_room_for_navigation(self):
        page = self.open_grid()
        self.wait_for_covers(0)
        probe = """([ratio, connection]) => {
            const grid = document.querySelector('#row-grid');
            const images = [...grid.querySelectorAll('.library-cover img')];
            const ahead = images.filter(img => img.getBoundingClientRect().top >= innerHeight);
            Object.defineProperty(window, 'devicePixelRatio', {value: ratio, configurable: true});
            Object.defineProperty(navigator, 'connection', {value: connection, configurable: true});
            for (const img of images) {
                Object.defineProperty(img, 'complete', {value: !ahead.includes(img), configurable: true});
            }
            for (const img of ahead) {
                if (img.src) img.dataset.src = img.src;
                img.removeAttribute('src');
            }
            const next = loadLibraryCovers(grid, 1);
            const started = () => ahead.filter(img => img.hasAttribute('src')).length;
            const first = started();
            if (next) Object.defineProperty(next, 'complete', {value: true});
            loadLibraryCovers(grid, 1);
            return [first, started()];
        }"""
        for ratio in (1, 2, 3):
            self.assertEqual(page.evaluate(probe, [ratio, {"effectiveType": "4g"}]), [2, 3])
        self.assertEqual(page.evaluate(probe, [1, {"effectiveType": "3g"}]), [1, 2])
        for connection in ({"effectiveType": "2g"}, {"saveData": True}):
            self.assertEqual(page.evaluate(probe, [1, connection]), [0, 0])

    def test_return_replans_covers_after_stream_append_behind_gallery(self):
        page = self.open_grid()
        self.wait_for_covers(0)
        page.evaluate("""() => {
            const fetchPage = window.fetch;
            window.fetch = async (...args) => {
                const response = await fetchPage(...args);
                if (args[1]?.headers?.['X-Library-Prefetch'] === 'page') {
                    const dialog = document.createElement('dialog');
                    dialog.id = 'comic-immersive';
                    document.body.append(dialog);
                    dialog.showModal();
                }
                return response;
            };
        }""")
        self.advance(2)
        page.wait_for_selector('#comic-immersive[open]')
        page.wait_for_timeout(350)
        self.assertFalse(page.locator('#row-grid [data-book-id="61"] .library-cover img').get_attribute("src"))
        page.evaluate("""() => {
            document.getElementById('comic-immersive').remove();
            window.dispatchEvent(new Event('calibre-comic-return'));
        }""")
        self.wait_for_covers(0)
        self.wait_for_covers(1)

    def test_filter_and_density_reveal_new_covers(self):
        page = self.open_grid(section="search")
        self.wait_for_covers(1)
        self.assertTrue(page.locator('#row-grid img[src][fetchpriority=low]').count())
        self.assertFalse(page.locator("#row-grid img").last.get_attribute("src"))
        page.fill("[name=quick]", "Book 59")
        self.wait_for_covers(0)
        self.assertTrue(page.locator("#row-grid img").last.evaluate("img => !!img.naturalWidth"))
        self.assertFalse(page.locator("#row-grid img").nth(50).get_attribute("src"))
        page.fill("[name=quick]", "")
        count = page.locator("#row-grid img[src]").count()
        page.locator(".ph-count").click()
        page.locator(".ph-range input").press("End")
        self.wait_for_covers(1)
        self.assertGreater(page.locator("#row-grid img[src]").count(), count)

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

    def test_superseded_jump_preserves_the_stream_anchor(self):
        page = self.open_grid()
        # Seven columns do not divide the 60 books per page evenly.
        page.set_viewport_size(dict(width=3840, height=2160))
        self.advance(2)
        self.advance(3)
        card = page.locator('#row-grid [data-book-id="140"]')
        card.evaluate("b => b.scrollIntoView({block:'center'})")
        page.wait_for_url("**/3?*")
        before = card.bounding_box()
        # Keep the first response pending while a second click replaces its destination.
        held = []
        page.route("**/newest/new/7/6*", lambda route: held.append(route))
        page.locator(".library-toolbar .library-jump").click()
        page.fill("#library-page-number", "6")
        with page.expect_request("**/newest/new/7/6*"):
            page.press("#library-page-number", "Enter")
        page.locator(".library-toolbar .library-numbers").get_by_text("4", exact=True).evaluate("a => a.click()")
        page.wait_for_selector('.library-toolbar [data-page="4"]')
        held[0].abort()
        page.go_back()
        page.wait_for_selector('.library-toolbar [data-page="3"]')
        for axis in ("x", "y"):
            self.assertAlmostEqual(card.bounding_box()[axis], before[axis], delta=2)

    def test_missing_anchor_restores_a_visible_neighbor(self):
        page = self.open_grid()
        self.advance(2)
        self.advance(3)
        page.locator('#row-grid [data-book-id="140"]').evaluate("b => b.scrollIntoView({block:'center'})")
        page.wait_for_url("**/3?*")
        # Simulate a book visible in this stream but absent from the restored page.
        neighbor, y = self.pane.evaluate("""pane => {
            const line = pane.getBoundingClientRect().top + pane.clientHeight * 0.3;
            const book = [...pane.querySelectorAll('#row-grid .book')].find(b => b.getBoundingClientRect().bottom > line);
            book.dataset.bookId = '9001';
            return [book.nextElementSibling.dataset.bookId, book.getBoundingClientRect().top];
        }""")
        self.jump(6)
        page.go_back()
        page.wait_for_selector('.library-toolbar [data-page="3"]')
        card = page.locator(f'#row-grid [data-book-id="{neighbor}"]')
        self.assertAlmostEqual(card.bounding_box()["y"], y, delta=2)

    def test_tablet_resize_keeps_deep_book(self):
        page = self.open_grid(tablet=True)
        portrait = dict(width=834, height=1194)
        self.jump(30)
        for n in range(31, 37):
            self.advance(n)
        book = page.locator('#row-grid [data-book-id="2120"]')
        book.evaluate("b => b.scrollIntoView({block:'center'})")
        page.wait_for_url("**/36?*")
        y = book.bounding_box()["y"]
        for viewport in (dict(width=1194, height=834), portrait):
            page.set_viewport_size(viewport)
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            page.wait_for_function("""y => Math.abs(document.querySelector('#row-grid [data-book-id="2120"]')
                .getBoundingClientRect().top - y) <= 2""", arg=y)
            self.assertIn("/36?", page.url)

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
        toolbar = page.locator(".library-toolbar")
        initial_height = toolbar.bounding_box()["height"]
        for n in range(2, 6):
            self.advance(n)
        self.assertEqual(page.locator("#row-grid .book").count(), 180)
        # Eviction rebases scrollTop upward while the reader is still going down.
        self.wait_for_covers(1)
        page.wait_for_selector(".stream-floating:not(.stream-away)")
        self.assertEqual(toolbar.bounding_box()["height"], initial_height)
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
        page.add_init_script("""window.addEventListener('pageshow', () => {
            const book = document.querySelector('#row-grid [data-book-id="105"]');
            window.beforeRestore = book?.getBoundingClientRect().top;
        })""")
        page.go_back()
        card.wait_for()
        self.assertAlmostEqual(card.bounding_box()["y"], y, delta=2)
        self.assertAlmostEqual(page.evaluate("window.beforeRestore"), y, delta=2)
        self.assertFalse(page.locator("#row-grid img").first.get_attribute("src"))

    def test_ranked_page_local_filter_preserves_current_batch(self):
        page = self.open_grid(section="search")
        self.advance(2)
        page.locator('[data-book-id="90"]').first.evaluate("c => c.scrollIntoView({block:'center'})")
        page.wait_for_url("**/2?*rank=saved")
        self.assertIn("page=2", page.get_attribute("#shelf-actions .postAction", "data-action"))
        page.fill("[name=quick]", "Writer")
        self.assertEqual(page.locator("#row-grid .book").count(), 60)
        self.assertEqual(page.locator("#row-grid .book").first.get_attribute("data-book-id"), "61")
        self.assertTrue(page.locator("#shelf-actions").is_hidden())
        page.fill("[name=quick]", "")
        self.advance(3)
        self.assertEqual(self.calls, [(1, None), (2, "page"), (3, "page")])

    def test_shelf_stream_uses_manual_order_and_switches_rows(self):
        page = self.open_grid(section="shelf")
        self.advance(2)
        page.locator('#row-grid [data-book-id="90"]').evaluate("c => c.scrollIntoView({block:'center'})")
        page.wait_for_url("**/shelf/order/7/2")
        page.locator("#list-button").evaluate("b => b.click()")
        self.assertEqual(page.locator("#row-grid .book").count(), 60)
        self.assertTrue(page.locator("#row-list table").is_visible())
        self.assertEqual(self.calls, [(1, None), (2, "page")])
