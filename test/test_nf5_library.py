"""Use real HTTP, since Playwright route interception disables the browser cache."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit
import json
import mimetypes
import re
import unittest

if __package__:
    from .test_library_controls import ROOT, library_page, sync_playwright
else:
    from test_library_controls import ROOT, library_page, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class LibraryPrefetchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open(self, touch=False, view="grid", order="new", script=""):
        self.requests = Counter()
        self.headers = []
        self.account = 1
        self.version = 1
        current = self
        static = ROOT / "static"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                path = urlsplit(self.path).path
                current.requests[self.path] += 1
                if path.startswith("/static/"):
                    asset = (static / path[8:]).resolve()
                    if static in asset.parents and asset.is_file():
                        return self.send(asset.read_bytes(), mimetypes.guess_type(path)[0])
                if path.startswith("/cover/"):
                    return self.send(b'<svg xmlns="http://www.w3.org/2000/svg" width="60" height="80"/>',
                                     "image/svg+xml", "private, max-age=2592000, immutable")
                if path.startswith("/newest/"):
                    number = int(path.rsplit("/", 1)[1])
                    if self.headers.get("X-Library-Prefetch"):
                        current.headers.append((self.headers["X-Library-Prefetch"],
                                                self.headers["X-Library-Restore-Order"]))
                        payload = dict(account=current.account, collection="newest", order=order,
                                       covers=[f"/cover/{number * 100 + i}/sm?c=1" for i in range(1, 7)])
                        return self.send(json.dumps(payload).encode(), "application/json")
                    books = [(f"Page {number} v{current.version}", "Writer")] * 16
                    html = library_page(order=order, current=number, endpoint="web.books_list", books=books)
                    html = re.sub(r'/cover/(\d+)"', lambda m: f'/cover/{number * 100 + int(m[1])}/sm?c=1"', html)
                    return self.send(html.encode(), "text/html; charset=utf-8")
                self.send_response(204)
                self.end_headers()

            def send(self, body, content_type, cache="no-store"):
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache)
                self.end_headers()
                self.wfile.write(body)

        class FixtureServer(ThreadingHTTPServer):
            # Allow the browser's parallel CSS and script connections during cold loads.
            request_queue_size = 32

        server = FixtureServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        Thread(target=server.serve_forever, daemon=True).start()
        page = self.browser.new_page(viewport={"width": 834 if touch else 1440, "height": 900}, has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(4500)
        page.add_init_script(f"localStorage.setItem('library.view.newest', '{view}');" + script)
        page.goto(f"http://127.0.0.1:{server.server_port}/newest/{order}/7/1")
        self.next_link = page.locator(".library-toolbar a[rel=next]")
        return page

    def test_busy_visible_cover_retries_same_version_without_touching_detached_images(self):
        page = self.open()
        requests = Counter()

        def busy(route):
            path = urlsplit(route.request.url).path
            requests[path] += 1
            if requests[path] == 1:
                route.fulfill(status=503, headers={"Retry-After": "1", "Cache-Control": "private, no-store"})
            else:
                route.continue_()

        page.route("**/cover/99*/**", busy)
        page.evaluate("""() => {
            for (const id of [9901, 9902, 9903, 9904]) {
                const img = new Image(60, 80);
                img.id = "probe" + id;
                img.style = "position:fixed;top:80px;left:40px";
                if (id === 9902) img.onerror = () => img.remove();
                document.body.append(img);
                img.src = "/cover/" + id + (id === 9903 ? "/sm" : id === 9904 ? "/og" : "/lg?c=abc");
            }
        }""")
        page.wait_for_function("() => document.querySelector('#probe9901').naturalWidth > 0")
        page.wait_for_function("() => document.querySelector('#probe9903').naturalWidth > 0")
        self.assertEqual(requests, {'/cover/9901/lg': 2, '/cover/9902/lg': 1,
                                    '/cover/9903/sm': 2, '/cover/9904/og': 1})

    def test_busy_series_retries_only_the_responsive_thumbnail(self):
        page = self.open()
        requests = []

        def cover(route):
            requests.append(urlsplit(route.request.url).path)
            if len(requests) == 1:
                return route.fulfill(status=503, headers={"Cache-Control": "private, no-store"})
            route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="60" height="80"/>')

        page.route("**/series_cover/**", cover)
        page.evaluate("""() => {
            const img = new Image(60, 80);
            img.id = "series";
            img.style = "position:fixed;top:80px;left:40px";
            img.srcset = "/series_cover/7/md 1x, /series_cover/7/lg 2x";
            img.src = "/series_cover/7/sm";
            document.body.append(img);
        }""")
        page.wait_for_function("() => document.querySelector('#series').naturalWidth > 0")
        self.assertEqual(requests, ['/series_cover/7/md'] * 2)

    def test_hover_warms_versioned_images_but_requests_a_fresh_page(self):
        page = self.open()
        tier = page.locator("#row-grid img").first.evaluate("""image => {
            const height = image.getBoundingClientRect().height * devicePixelRatio;
            return height <= 225 ? 'sm' : height <= 450 ? 'md' : 'lg';
        }""")
        with page.expect_response(f"**/cover/201/{tier}?c=1"):
            self.next_link.hover()
        self.assertEqual(self.headers, [("covers", "new")])
        self.assertEqual(page.locator(".library-counter b").first.inner_text(), "1")
        self.assertLessEqual(sum(n for path, n in self.requests.items() if path.startswith("/cover/2")), 6)
        self.version = 2
        self.next_link.click()
        page.wait_for_selector("#row-grid .library-title-link:text('Page 2 v2')")
        page.locator("#row-grid img").first.evaluate("img => img.decode()")
        self.assertEqual({k: n for k, n in self.requests.items() if k.startswith("/cover/201/")},
                         {f"/cover/201/{tier}?c=1": 1})

    def test_grid_scales_up_without_refetching_smaller_versions(self):
        page = self.open(script="Object.defineProperty(navigator,'connection',{value:{effectiveType:'4g'}})")
        page.wait_for_selector('#row-grid img[src="/cover/101/md?c=1"]')
        page.set_viewport_size({"width": 3840, "height": 2160})
        page.wait_for_selector('#row-grid img[src="/cover/101/lg?c=1"]')
        page.locator("#row-grid img").first.evaluate("img => img.decode()")
        page.set_viewport_size({"width": 834, "height": 900})
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        self.assertEqual(page.locator("#row-grid img").first.get_attribute("src"), "/cover/101/lg?c=1")
        self.assertEqual(self.requests["/cover/101/lg?c=1"], 1)

    def test_touch_account_mismatch_never_warms_images(self):
        page = self.open(touch=True)
        self.account = 2
        with page.expect_response(lambda r: "application/json" in r.headers.get("content-type", "")):
            self.next_link.dispatch_event("pointerdown", {"pointerType": "touch", "isPrimary": True})
        page.wait_for_timeout(250)
        self.assertEqual(len(self.headers), 1)
        self.assertFalse(any(path.startswith("/cover/2") for path in self.requests))

    def test_adaptive_cover_limits_preserve_prefix_and_revision(self):
        page = self.open()
        for connection, tiers in [({}, ["sm", "md", "md", "lg"]),
                                  ({"effectiveType": "3g"}, ["sm", "md", "md", "md"]),
                                  ({"saveData": True}, ["sm"] * 4)]:
            result = page.evaluate("""connection => {
                Object.defineProperty(navigator, 'connection', {value: connection, configurable: true});
                return [225, 226, 450, 451].map(h => coverSource('/prefix/cover/3/sm?c=abc', h));
            }""", connection)
            self.assertEqual(result, [f"/prefix/cover/3/{tier}?c=abc" for tier in tiers])

    def test_toolbar_gutter_does_not_depend_on_late_density_button(self):
        page = self.open()
        before, after = page.evaluate("""() => {
            const control = document.querySelector('.library-adjust .ph-count');
            const left = () => document.querySelector('.library-adjust').getBoundingClientRect().left;
            const x = left();
            control.remove();
            return [x, left()];
        }""")
        self.assertEqual(before, after)

    def test_preview_uses_only_a_cached_copy_of_the_same_revision(self):
        page = self.open()
        result = page.evaluate("""async () => {
            const small = new Image();
            small.src = '/cover/910/sm?c=1';
            await small.decode();
            const image = document.querySelector('#row-grid img');
            await image.decode();
            // Keep the full-size request pending until the preview has painted.
            Object.defineProperty(image, 'complete', {value:false});
            for (const revision of ['2','1']) {
                const url = '/cover/910/md?c=' + revision;
                Object.defineProperty(image, 'src', {value:new URL(url, location.href).href, configurable:true});
                await previewCachedCover(image);
                if (revision === '2' && image.style.backgroundImage) return 'stale';
            }
            return 'ok';
        }""")
        self.assertEqual(result, "ok")
        page.wait_for_function("document.querySelector('#row-grid img').style.backgroundImage")
        page.locator("#row-grid img").first.dispatch_event("load")
        self.assertFalse(page.locator("#row-grid img").first.evaluate("img => img.style.backgroundImage"))
        self.assertEqual(self.requests["/cover/910/sm?c=1"], 1)
        self.assertEqual(self.requests["/cover/910/sm?c=2"], 0)

    def test_touch_cancel_and_cross_collection_do_not_warm(self):
        page = self.open(touch=True)
        self.next_link.evaluate("""link => {
            const touch = () => link.dispatchEvent(new PointerEvent('pointerdown',
                {bubbles:true, pointerType:'touch', isPrimary:true}));
            const url = link.href;
            link.href = url.replace('/7/2', '/8/2');
            touch();
            link.href = url;
        }""")
        page.wait_for_timeout(200)
        self.assertFalse(self.headers)
        self.next_link.evaluate("""link => {
            link.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true, pointerType:'touch', isPrimary:true}));
            link.dispatchEvent(new PointerEvent('pointercancel', {bubbles:true, pointerType:'touch', isPrimary:true}));
        }""")
        page.wait_for_timeout(200)
        self.assertFalse(any(path.startswith("/cover/2") for path in self.requests))
        self.next_link.tap()
        page.wait_for_selector("#row-grid .library-title-link:text('Page 2 v1')")
        self.assertEqual(page.locator(".library-counter b").first.inner_text(), "2")

    def test_no_speculation_for_ineligible_actions(self):
        page = self.open()
        for selector in (".library-toolbar a[rel=next]", "#random", "#nav_author a"):
            page.locator(selector).first.dispatch_event("pointerover", {"pointerType": "mouse"})
            page.locator(selector).first.dispatch_event("pointerout", {"pointerType": "mouse"})
        page.locator("#random").hover()
        page.wait_for_timeout(400)
        page.locator("#list-button").click()
        self.next_link.hover()
        page.wait_for_timeout(400)
        self.assertFalse(self.headers)

    def test_data_saver_and_shuffle_never_speculate(self):
        for options in ({"script": "Object.defineProperty(navigator,'connection',{value:{saveData:true}})"},
                        {"order": "random"}):
            page = self.open(**options)
            self.next_link.hover()
            page.wait_for_timeout(400)
            self.assertFalse(self.headers)
            page.close()
