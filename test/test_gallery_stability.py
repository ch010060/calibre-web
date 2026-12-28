"""Late scripts, images and related books must not move gallery controls or pages."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_gallery_toolbar import ROOT, book_page, sync_playwright
else:
    from test_gallery_toolbar import ROOT, book_page, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class GalleryStabilityTest(unittest.TestCase):
    def test_optional_assets_follow_the_rendered_controls(self):
        state = dict(status="reading", page=15, total=32, when=None)
        gallery = book_page(["cbz"], thumbnails=True, hub=state, full_page=True)
        for path in ("compromise.min.js", "readmore.min.js", "uploadprogress.js", "upload.css"):
            self.assertNotIn(path, gallery)
        self.assertEqual(gallery.count("libs/plugins.js"), 1)
        self.assertIn('<script defer fetchpriority="low" src="/static/js/libs/plugins.js">', gallery)
        described = book_page(["cbz"], thumbnails=True, hub=state, full_page=True, description="Story")
        self.assertNotIn("compromise.min.js", described)
        self.assertLess(described.index("readmore.min.js"), described.index("caliBlur.js"))
        fallback = book_page(["zip", "cbr"], thumbnails=True, hub=state, full_page=True, description="Story")
        self.assertNotIn("gallery-hub.css", fallback)
        self.assertIn("compromise.min.js", fallback)
        self.assertIn("readmore.min.js", fallback)
        legacy = book_page(["epub"], full_page=True, description="Story", upload=True)
        self.assertLess(legacy.index("compromise.min.js"), legacy.index("caliBlur.js"))
        self.assertLess(legacy.index("readmore.min.js"), legacy.index("caliBlur.js"))
        self.assertLess(legacy.index("uploadprogress.js"), legacy.index("main.js"))
        self.assertIn("upload.css", legacy)
        self.assertIn('<script src="/static/js/libs/plugins.js">', legacy)
        self.assertIn('id="form-upload"', legacy)

    def test_gallery_pane_has_its_final_offset_before_stylesheets(self):
        state = dict(status="reading", page=15, total=32, when=None)
        html = book_page(["cbz"], thumbnails=True, hub=state, full_page=True)
        self.assertIn('class="col-sm-10 comic-pane"', html)
        head = html.split("</head>", 1)[0]
        legacy = book_page(["epub"], full_page=True)
        self.assertNotIn('class="col-sm-10 comic-pane"', legacy)
        for path in ("gallery-hub.css", "gallery-tags.css", "page-favorites-detail.css"):
            self.assertEqual(html.count(path), 1)
            self.assertGreater(head.index(path), head.index("caliBlur_override.css"))
            self.assertNotIn(path, legacy)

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
        self.maxDiff = None
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.add_init_script("""for (const mode of ["landscape", "portrait"])
            localStorage.setItem("caliBlur.sidebar." + mode, "collapsed");""")
        state = dict(status="reading", page=15, total=32, when=None)
        html = book_page(["cbz"], thumbnails=True, hub=state, title="Summer",
                         custom=[("First", True), ("Second", False), ("Missing", None)],
                         languages=[dict(lang_code="zho", language_name="中文")])
        html = html.replace('<body class="book blur">', """
            <meta name="personal-shelves-url" content="/ps" data-zh="1" data-csrf="test">
            <link rel="stylesheet" href="/static/css/personal-shelves.css">
            <script defer src="/static/js/personal-shelves.js"></script>
            <script defer src="/static/js/reading-source.js" data-account="1"></script>
            <body class="book blur sidebar-collapsed">
        """)
        page.add_init_script("""history.replaceState({readingSource:{
            account:"1", view:"book", id:7, ids:[7,8], depth:1, label:"Shelf"}}, "");""")
        cover = '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="320"/>'
        held = {}

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/book/7":
                return route.fulfill(content_type="text/html", body=html)
            if path == "/ps":
                return route.fulfill(json=dict(favorite=[7], later=[7], custom=[]))
            if path in ("/static/js/caliBlur.js", "/web.get_cover"):
                held[path] = route
                return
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
            for width in (320, 390, 834, 1024, 1366, 1440, 1920, 2560, 3840):
                page.set_viewport_size(dict(width=width, height=1100))
                result[width] = page.evaluate("""async () => {
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    return ['#detailcover', '#title', '.gh-status progress', '.gh-buttons', '.gallery-download',
                            '.gh-primary', '.gh-menu', '.gh-tools', '#thumbs-grid'].map(selector => {
                        const rect = document.querySelector(selector).getBoundingClientRect();
                        return [rect.x, rect.y, rect.width];
                    });
                }""")
            return result

        page.route("**/*", serve)
        page.goto("http://gallery.test/book/7", wait_until="commit")
        page.wait_for_selector("#thumbs-grid a")
        fields = page.locator(".real_custom_columns")
        self.assertTrue(fields.filter(has_text="First").locator(".glyphicon-ok").is_visible())
        self.assertTrue(fields.filter(has_text="Second").locator(".glyphicon-remove").is_visible())
        self.assertEqual(fields.count(), 2)
        self.assertTrue(page.locator(".gh-locate").is_disabled())
        before = positions()
        held["/static/js/caliBlur.js"].fulfill(path=ROOT / "static/js/caliBlur.js")
        page.wait_for_selector(".gh-back")
        self.assertEqual(page.locator(".blur-wrapper, img.bg-blur").count(), 0)
        self.assertTrue(page.locator(".gh-locate").is_enabled())
        page.wait_for_selector(".ps-gallery .ps-toggle")
        self.assertEqual(before, positions())
        with page.expect_request("**/web.gallery_related"):
            held["/web.get_cover"].fulfill(content_type="image/svg+xml", body=cover)
        self.assertEqual(before, positions())
        related = dict(title="Winter " * 30, url="/book/9", status="new", cover="/related.svg")
        with page.expect_request("**/related.svg"):
            held["/web.gallery_related"].fulfill(json=dict(
                authors=[dict(id=2, name="Writer", count=3, books=[related] * 3)], similar=[]))
        page.wait_for_selector(".gh-more")
        self.assertEqual(before, positions())
        held["/related.svg"].fulfill(content_type="image/svg+xml", body=cover)
        page.wait_for_function("() => document.querySelector('.gh-discover img').naturalWidth > 0")
        self.assertEqual(before, positions())

        # With an uncached count, the density buttons precede the first grid measurement.
        html = html.replace('data-page-count="32"', 'data-page-count="0"')
        page.set_viewport_size(dict(width=1366, height=1024))
        page.route("**/web.page_count", lambda route: held.update(count=route))
        page.route("**/favorites", lambda route: route.fulfill(status=503))
        with page.expect_request("**/web.page_count"):
            page.reload(wait_until="commit")
        page.wait_for_selector("#favorite-pages [role=status]")

        def controls():
            return page.locator("#favorite-pages .gh-density, #favorite-pages [role=status]").evaluate_all(
                "els => els.map(el => { const r = el.getBoundingClientRect(); return [r.x, r.y, r.width]; })")

        initial = controls()
        held["count"].fulfill(json=dict(count=32))
        held["/static/js/caliBlur.js"].fulfill(path=ROOT / "static/js/caliBlur.js")
        page.wait_for_selector(".gh-continuous #thumbs-grid a")
        self.assertEqual(initial, controls())
