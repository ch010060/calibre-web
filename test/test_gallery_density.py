"""Responsive continuous gallery with delayed images and mixed page geometry."""
import unittest
from urllib.parse import parse_qs, urlsplit

if __package__:
    from .test_gallery_toolbar import ROOT, book_page, sync_playwright
else:
    from test_gallery_toolbar import ROOT, book_page, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class GalleryDensityTest(unittest.TestCase):
    def test_density(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                with self.subTest(engine=engine.name):
                    browser = engine.launch(**({"channel": "chrome"} if engine.name == "chromium" else {}))
                    try:
                        self.exercise(browser)
                    finally:
                        browser.close()

    def exercise(self, browser):
        page = browser.new_page(viewport=dict(width=2560, height=1360))
        page.set_default_timeout(6000)
        page.add_init_script("""localStorage.setItem('caliBlur.sidebar.landscape','collapsed')""")
        state = dict(status="reading", page=680, total=806, when=None)
        html = book_page(["cbz"], title="Mixed", pages=806, thumbnails=True, hub=state)
        mask = "00" + "11111110" * 100 + "1111"
        html += """<script defer src="/static/js/comic-prefetch.js"
            data-gallery='{"count":1,"account":1}' data-original="/original/1"
            data-revision="test"></script>"""
        held, errors = [], []
        page.add_init_script("""Object.defineProperty(navigator, 'connection',
            {value:{effectiveType:'4g', downlink:100}})""")
        page.on("pageerror", lambda error: errors.append(str(error)))
        delay = True

        def image(route):
            route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="320" height="90"/>')

        def serve(route):
            url = urlsplit(route.request.url)
            path = url.path
            if path == "/book/7":
                return route.fulfill(content_type="text/html", body=html.replace(
                    'id="thumbs-grid"', f'id="thumbs-grid" data-page-layout="{mask}"'))
            if path.startswith("/static/"):
                return route.fulfill(path=ROOT / path[1:])
            if path == "/favorites":
                return route.fulfill(json=dict(items=[], revision="1"))
            if path == "/web.gallery_status":
                return route.fulfill(json=state)
            if path == "/web.gallery_related":
                return route.fulfill(json=dict(authors=[], similar=[]))
            if path == "/original/1":
                return route.fulfill(status=204)
            # Removing the retry button can trigger a 512px hover preview at the same path.
            if (delay and path.startswith("/web.page_thumb/") and int(path.split("/")[-1]) > 28
                    and parse_qs(url.query).get("w") == ["160"]):
                held.append(route)
                return
            if path.startswith("/read/"):
                return route.fulfill(content_type="text/html", body="<p>Reader</p>")
            image(route)

        page.route("**/*", serve)
        with page.expect_request("**/original/1?*"):
            page.goto("http://gallery.test/book/7", wait_until="domcontentloaded")
        page.wait_for_selector(".gh-horizontal [data-page='40']")
        grid = page.locator("#thumbs-grid")

        def boxes():
            return grid.evaluate("""g => [...g.children].slice(0,40).map(c => {
                const r=c.getBoundingClientRect(); return [r.x,r.y,r.width,r.height];
            })""")

        page.wait_for_function("document.querySelectorAll('#thumbs-grid img[src]').length === 34")
        before = boxes()
        self.assertGreater(before[0][3], 2 * before[2][3])
        # Block all six extra downloads. The first batch must still warm the
        # reader, and retrying a failed image must not bypass the queue.
        self.assertEqual(len(held), 6)
        failed = held.pop(0)
        failed.fulfill(status=503)
        page.wait_for_selector(".gh-retry")
        page.locator(".gh-retry").click()
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        self.assertEqual(len(held), 6)
        delay = False
        with page.expect_request(failed.request.url + "&retry=*"):
            for route in held:
                image(route)
        page.wait_for_function("""[...document.querySelectorAll('#thumbs-grid img')].every(i=>i.naturalWidth)""")
        self.assertEqual(before, boxes())
        first_width = before[0][2]
        page.click(".gh-density button:first-of-type")
        self.assertLess(boxes()[0][2], first_width)
        page.click(".gh-locate")
        current = grid.locator('[data-page="680"]')
        y = current.bounding_box()["y"]
        self.assertTrue(50 < y < 1250)
        self.assertLess(grid.locator("img").count(), 400)
        current.click()
        page.click(".gh-controls a")
        page.wait_for_url("**/read/7/cbz?p=680")
        page.go_back()
        page.wait_for_function("""y=>Math.abs((document.querySelector('[data-page="680"]')
            ?.getBoundingClientRect().top ?? -100) - y) < 3""", arg=y)
        page.set_viewport_size(dict(width=390, height=844))
        page.wait_for_selector(".gh-density select")
        self.assertEqual(page.input_value(".gh-density select"), "dense")
        page.select_option(".gh-density select", "large")
        page.click(".gh-locate")
        self.assertTrue(50 < current.bounding_box()["y"] < 800)
        self.assertEqual(page.evaluate("localStorage.getItem('gallery-density.1.desktop')"), "large")
        self.assertIsNone(page.evaluate("localStorage.getItem('gallery-density.1.phone')"))
        self.assertLessEqual(grid.evaluate("g=>g.scrollWidth-g.clientWidth"), 1)
        mask = "001" + "0" * 803
        page.goto("http://gallery.test/book/7?portrait")
        page.wait_for_selector(".gh-continuous")
        self.assertGreater(boxes()[2][2], 2 * boxes()[0][2])
        self.assertFalse(errors)
