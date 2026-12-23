"""Exercise real templates on WebKit with simulated iPhone cutouts."""
import re
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_gallery_toolbar import book_page
    from .test_library_controls import ROOT, SITE, library_page, serve_library, sync_playwright
    from .test_reader_rendering import fixture
else:
    from test_gallery_toolbar import book_page
    from test_library_controls import ROOT, SITE, library_page, serve_library, sync_playwright
    from test_reader_rendering import fixture


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class SafeAreaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.webkit.launch()
        cls.addClassCleanup(cls.browser.close)

    def render(self, html):
        # Playwright's desktop WebKit exposes only zero-valued safe-area insets.
        def serve(route):
            path = ROOT / urlsplit(route.request.url).path.lstrip("/")
            if path.suffix == ".css" and path.is_file():
                css = re.sub(r"env\(safe-area-inset-(left|right)(?:,[^)]*)?\)",
                             "var(--notch, 0px)", path.read_text())
                css = re.sub(r"env\(safe-area-inset-bottom(?:,[^)]*)?\)", "21px", css)
                return route.fulfill(body=css, content_type="text/css")
            return serve_library(route, html)

        page = self.browser.new_page(has_touch=True)
        self.addCleanup(page.close)
        page.route("**/*", serve)
        page.goto(SITE)
        page.add_style_tag(content="@media (orientation: landscape) { :root { --notch: 56px } }")
        return page

    def test_rotate_without_reloading(self):
        for html, controls in (
            (library_page(), ".library-sort summary, #list-button, .library-next"),
            (library_page(section="search"), ".search-modes button, #list-button, .library-next"),
            (book_page(["cbz"], thumbnails=True), ".gallery-read, #thumbs-grid a"),
        ):
            page = self.render(html)
            for width, height in ((844, 390), (390, 844), (667, 375)):
                with self.subTest(width=width, controls=controls):
                    page.set_viewport_size(dict(width=width, height=height))
                    inset = 56 if width > height else 0
                    bounds = page.locator(controls).evaluate_all("""items => items
                        .map(el => el.getBoundingClientRect()).filter(r => r.width)
                        .map(r => [r.left, r.right])""")
                    self.assertGreaterEqual(len(bounds), 3)
                    self.assertGreaterEqual(min(left for left, _ in bounds), inset - 1)
                    self.assertLessEqual(max(right for _, right in bounds), width - inset + 1)

    def test_reader_settings_fit_without_clipping_labels(self):
        html = fixture(b"", []).test_client().get("/").get_data(as_text=True)
        # Render only the settings UI without asking the reader to open an archive.
        page = self.render(re.sub(r"<script\b.*?</script>", "", html, flags=re.S))
        page.evaluate("document.getElementById('settings-modal').classList.add('md-show')")
        page.add_style_tag(content="#settings-modal .md-content {transform: none; transition: none}")
        for width, height in ((390, 844), (844, 390), (320, 640), (568, 320), (834, 1194)):
            with self.subTest(width=width):
                page.set_viewport_size(dict(width=width, height=height))
                box = page.locator("#settings-modal").bounding_box()
                self.assertGreaterEqual(box["x"], 55 if width > height else 0)
                self.assertLessEqual(box["y"] + box["height"], height - 20)
                overflow = page.locator(".settings-column").evaluate_all("""items => items.map(
                    el => el.scrollWidth - el.clientWidth)""")
                self.assertEqual(overflow, [0, 0])
