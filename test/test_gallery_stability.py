"""The delayed related-books rail must not move gallery controls or pages."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_gallery_toolbar import ROOT, book_page, sync_playwright
else:
    from test_gallery_toolbar import ROOT, book_page, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class GalleryStabilityTest(unittest.TestCase):
    def test_delayed_related_books(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                with self.subTest(engine=engine.name):
                    browser = engine.launch(**({"channel": "chrome"} if engine.name == "chromium" else {}))
                    try:
                        self.check_layout(browser)
                    finally:
                        browser.close()

    def check_layout(self, browser):
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.add_init_script("""for (const mode of ["landscape", "portrait"])
            localStorage.setItem("caliBlur.sidebar." + mode, "collapsed");""")
        state = dict(status="new", page=0, total=32, when=None)
        html = book_page(["cbz"], thumbnails=True, hub=state, title="Summer",
                         languages=[dict(lang_code="zho", language_name="中文")])
        cover = '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="320"/>'
        held = {}

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                return route.fulfill(content_type="text/html", body=html)
            if path.startswith("/static/"):
                return route.fulfill(path=ROOT / path[1:])
            if path in ("/web.gallery_related", "/related.svg"):
                held[path] = route
                return
            if path == "/favorites":
                return route.fulfill(json=dict(items=[], revision="1"))
            if route.request.resource_type == "image":
                return route.fulfill(content_type="image/svg+xml", body=cover)
            route.fulfill(status=204)

        def positions():
            result = {}
            for width in (390, 834, 1024, 1440, 1920):
                page.set_viewport_size(dict(width=width, height=1100))
                result[width] = page.evaluate("""async () => {
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    return ['.gh-status progress', '.gh-buttons', '.gh-tools', '#thumbs-grid'].map(selector => {
                        const rect = document.querySelector(selector).getBoundingClientRect();
                        return [rect.x, rect.y, rect.width];
                    });
                }""")
            return result

        page.route("**/*", serve)
        with page.expect_request("**/web.gallery_related"):
            page.goto("http://gallery.test/")
        before = positions()
        related = dict(title="Winter " * 30, url="/book/9", status="new", cover="/related.svg")
        with page.expect_request("**/related.svg"):
            held["/web.gallery_related"].fulfill(json=dict(
                authors=[dict(id=2, name="Writer", count=3, books=[related] * 3)], similar=[]))
        page.wait_for_selector(".gh-more")
        self.assertEqual(before, positions())
        held["/related.svg"].fulfill(content_type="image/svg+xml", body=cover)
        page.wait_for_function("() => document.querySelector('.gh-discover img').naturalWidth > 0")
        self.assertEqual(before, positions())
