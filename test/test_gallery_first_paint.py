"""A short gallery must not download invisible pages ahead of the cover or NF."""
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

if __package__:
    from .test_gallery_toolbar import ROOT, book_page, sync_playwright
else:
    from test_gallery_toolbar import ROOT, book_page, sync_playwright


class GalleryFirstPaintTest(unittest.TestCase):
    def test_startup_compiles_once_without_a_request(self):
        from flask import Flask
        from cps.main import jinjia, preload_gallery_templates

        app = Flask("cps")
        app.register_blueprint(jinjia)
        env = app.jinja_env
        with patch.object(env, "compile", wraps=env.compile) as compile_template:
            preload_gallery_templates(app)
            self.assertEqual(compile_template.call_count, 3)
            for name in ("detail.html", "gallery_controls.html", "gallery_hub.html"):
                env.get_template(name)
            self.assertEqual(compile_template.call_count, 3)

    def test_missing_template_does_not_block_startup_or_other_templates(self):
        from flask import Flask
        from jinja2 import DictLoader
        from cps.main import preload_gallery_templates

        app = Flask("cps")
        app.jinja_loader = DictLoader({"gallery_controls.html": "", "gallery_hub.html": ""})
        with self.assertLogs(app.logger, level="WARNING") as logs:
            preload_gallery_templates(app)
        self.assertIn("detail.html", logs.output[0])
        self.assertEqual(len(app.jinja_env.cache), 2)

    def test_only_legacy_pages_load_legacy_layout_helpers(self):
        state = dict(status="new", page=0, total=32, when=None)
        gallery = book_page(["cbz"], thumbnails=True, hub=state, full_page=True)
        legacy = book_page(["epub"], full_page=True)
        for script in ("intention.min.js", "context.min.js"):
            self.assertNotIn(script, gallery)
            self.assertIn(script, legacy)

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_visible_first_and_reader_warmup(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                with self.subTest(engine=engine.name):
                    browser = engine.launch(**({"channel": "chrome"} if engine.name == "chromium" else {}))
                    try:
                        self.check_viewport(browser)
                    finally:
                        browser.close()

    def check_viewport(self, browser):
        page = browser.new_page(viewport=dict(width=390, height=240))
        page.set_default_timeout(6000)
        page.add_init_script("""Object.defineProperty(navigator, 'connection',
            {value:{effectiveType:'4g', downlink:100}})""")
        state = dict(status="new", page=0, total=320, when=None)
        html = book_page(["cbz"], pages=320, thumbnails=True, hub=state)
        html += """<script defer src="/static/js/comic-prefetch.js"
            data-gallery='{"count":1,"account":1}' data-original="/original/1"
            data-revision="test"></script>"""
        requests = []
        held = []
        hold_hub = True

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/book/7":
                return route.fulfill(content_type="text/html", body=html)
            if path == "/static/js/gallery-hub.js" and hold_hub:
                held.append(route)
                return
            if path.startswith("/static/"):
                return route.fulfill(path=ROOT / path[1:])
            if path == "/favorites":
                return route.fulfill(json=dict(items=[], revision="1"))
            if path.startswith("/web.page_thumb/"):
                requests.append(int(path.rsplit("/", 1)[1]))
            if route.request.resource_type == "image":
                return route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg"/>')
            route.fulfill(status=204)

        page.route("**/*", serve)
        grid = page.locator("#thumbs-grid")
        for height in (240, 844):
            requests.clear()
            page.set_viewport_size(dict(width=390, height=height))
            with page.expect_request("**/gallery-hub.js"):
                page.goto(f"http://gallery.test/book/7?h={height}", wait_until="commit")
            page.wait_for_selector("#thumbs-grid a")
            tabs = page.locator("#favorite-pages [role=group] button")
            self.assertTrue(tabs.first.inner_text().endswith(" 320"))
            saved_x = tabs.nth(1).bounding_box()["x"]
            visible = grid.evaluate("""g => Array.from(g.querySelectorAll('a')).filter(a =>
                a.getBoundingClientRect().top < innerHeight).map(a => Number(a.dataset.page))""")
            self.assertEqual(bool(visible), height > 240)
            self.assertEqual(visible, grid.evaluate("""g => Array.from(g.querySelectorAll('img[src]'),
                i => Number(i.closest('a').dataset.page))"""))
            with page.expect_request("**/original/1?*"):
                held.pop().fulfill(path=ROOT / "static/js/gallery-hub.js")
            self.assertAlmostEqual(tabs.nth(1).bounding_box()["x"], saved_x, delta=1)
            if not visible:
                self.assertEqual(requests, [])
                grid.locator("a").first.scroll_into_view_if_needed()
                page.wait_for_function("document.querySelector('#thumbs-grid img').naturalWidth > 0")
            else:
                self.assertTrue(set(visible).issubset(requests))
            page.goto("about:blank")

        hold_hub = False
        page.add_init_script("""if (location.search === '?restore') history.replaceState({galleryScroll:{
            book:'7', tab:'all', all:{page:220, offset:0}}}, '')""")
        requests.clear()
        page.goto("http://gallery.test/book/7?restore")
        page.wait_for_function("""document.querySelector('#thumbs-grid [data-page="220"] img')?.naturalWidth > 0""")
        self.assertFalse([n for n in requests if n <= 28])

        # A rejected cache revision defers the count until after hub startup.
        original = html
        html = book_page(["cbz"], pages=0, thumbnails=True, hub=state)
        page.set_viewport_size(dict(width=1920, height=879))
        counts = []
        page.route("**/web.page_count", lambda route: counts.append(route))
        with page.expect_request("**/web.page_count"):
            page.goto("http://gallery.test/book/7?late", wait_until="domcontentloaded")
        page.wait_for_function("!!document.querySelector('#thumbs-grid').galleryPages.render")
        saved_x = tabs.nth(1).bounding_box()["x"]
        counts.pop().fulfill(json={"count": 320})
        page.wait_for_selector("#thumbs-grid img[src]")
        self.assertAlmostEqual(tabs.nth(1).bounding_box()["x"], saved_x, delta=1)
        self.assertEqual(grid.locator("img").first.get_attribute("fetchpriority"), "high")

        # Without measured slots the original paged fallback must remain usable.
        html = original.replace('<script src="/static/js/gallery-scroll.js"></script>', '')
        page.goto("http://gallery.test/book/7?fallback")
        self.assertFalse(page.evaluate("!!window.prepareGalleryGrid"))
        self.assertEqual(grid.locator("img[src][loading=eager]").count(), 8)
        self.assertEqual(grid.locator("img[src][loading=lazy]").count(), 20)
