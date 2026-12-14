"""Book detail gallery in real Chrome, without a library, user session or network."""
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from jinja2 import Environment, FileSystemLoader

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1] / "cps"
URL = "http://gallery.test/"
PREVIEW = ".hover-zoom-window:visible img"


def detail_fragment(formats=None):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(yesno=lambda value, yes, no: yes if value else no,
                       get_series_srcset=str, get_cover_srcset=str, cache_timestamp=str,
                       last_modified=lambda book: 123, content_page_count=lambda book: 26)

    def url_for(endpoint, **values):
        if endpoint == "static":
            return "/static/" + values["filename"]
        if endpoint == "web.get_cover":
            return "/cover/" + values["resolution"]
        if endpoint == "web.read_book":
            return "/read/7/cbz"
        if endpoint == "web.page_thumb":
            return "/thumb/{book_id}/{page}".format(**values)
        if endpoint == "web.page_original":
            return "/original/{book_id}/{page}".format(**values)
        return "/unused"

    return env.get_template("detail.html").render(
        is_xhr=True, url_for=url_for, _=str, config={"config_content_thumbs_enabled": True}, page_order_version="v2n",
        g={"user": dict(role_download=lambda: False, role_viewer=lambda: True,
                        role_edit=lambda: False, is_anonymous=True)},
        entry=dict(id=7, title="Test", reader_list=formats or ["cbz"], ratings=[], languages=[], pubdate="0101-01-01"),
    )


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class GalleryPreviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)
        cls.html = """<!doctype html>
            <link rel="stylesheet" href="/static/css/libs/bootstrap.min.css">
            <link rel="stylesheet" href="/static/css/style.css">
            <link rel="stylesheet" href="/static/css/caliBlur_override.css">
            <script src="/static/js/libs/jquery.min.js"></script>
            <script src="/static/js/libs/jquery.form.min.js"></script>
            <script src="/static/js/libs/underscore-umd-min.js"></script>
        """ + detail_fragment()

    def gallery(self, touch=False):
        page = self.browser.new_page(viewport={"width": 1200, "height": 800}, has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(3000)
        self.previews = []
        self.originals = []
        self.errors = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.path == "/":
                return route.fulfill(body=self.html, content_type="text/html")
            if url.path.startswith("/static/"):
                return route.fulfill(path=ROOT / url.path.lstrip("/"))
            if url.path.startswith("/original/"):
                self.originals.append(url.path)
                return route.fulfill(content_type="image/svg+xml",
                                     body='<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="2400"/>')
            if url.path.startswith(("/thumb/", "/cover/")):
                width = int(parse_qs(url.query).get("w", ["300"])[0])
                if width == 512:
                    self.previews.append(url.path)
                return route.fulfill(content_type="image/svg+xml", body=(
                    f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{width * 1.5}"/>'
                ))
            route.fulfill(body="", content_type="text/html")

        page.route("**/*", serve)
        page.goto(URL)
        return page

    def test_portrait_fills_height_and_only_follows_x(self):
        page = self.gallery()
        preview = page.locator(PREVIEW)
        for target in (page.locator("#detailcover"), page.locator("#thumbs-grid a").nth(4)):
            target.hover(position={"x": 12, "y": 12})
            first = preview.bounding_box()
            self.assertEqual((first["y"], first["height"]), (0, 800))
            self.assertAlmostEqual(first["width"], 800 / 1.5, delta=1)
            target.hover(position={"x": 12, "y": 52})
            self.assertEqual(preview.bounding_box(), first)
            target.hover(position={"x": 32, "y": 52})
            self.assertEqual(preview.bounding_box(), dict(first, x=first["x"] + 20))

    def test_gallery_preview_never_covers_the_next_column(self):
        page = self.gallery()
        preview = page.locator(PREVIEW)
        links = page.locator("#thumbs-grid a")
        for width, columns in ((1200, 6), (540, 3)):
            page.set_viewport_size({"width": width, "height": 910})
            for index in range(columns - 1):
                link = links.nth(index)
                link.hover()
                rect = link.bounding_box()
                box = preview.bounding_box()
                self.assertGreaterEqual(box["x"], 0)
                self.assertLess(box["x"], rect["x"])
                self.assertLessEqual(box["x"] + box["width"], links.nth(index + 1).bounding_box()["x"])
                self.assertAlmostEqual(box["width"] * 1.5, box["height"], delta=1)
                if rect["x"] > rect["width"] + 16:
                    self.assertLessEqual(box["x"] + box["width"], rect["x"] - 15)
                    link.hover(position={"x": rect["width"] - 2, "y": 15})
                    moved = preview.bounding_box()
                    self.assertEqual(moved["width"], box["width"])
                    self.assertLessEqual(moved["x"] + moved["width"], rect["x"] - 15)
                page.mouse.move(0, 0)
                preview.wait_for(state="hidden")

    def test_narrow_window_can_pan_cover_and_resize(self):
        page = self.gallery()
        page.set_viewport_size({"width": 540, "height": 910})
        cover = page.locator("#detailcover")
        preview = page.locator(PREVIEW)
        cover.hover(position={"x": 2, "y": 20})
        normal = preview.bounding_box()
        self.assertEqual((normal["width"], normal["height"], normal["y"]), (297, 446, 232))
        page.keyboard.down("Shift")
        self.assertEqual(preview.bounding_box(), dict(x=0, y=0, width=607, height=910))
        cover.hover(position={"x": cover.bounding_box()["width"] - 2, "y": 20})
        self.assertEqual(preview.bounding_box(), dict(x=-67, y=0, width=607, height=910))
        page.set_viewport_size({"width": 540, "height": 780})
        page.wait_for_function("() => document.querySelector('.hover-zoom-window img')?.height === 780")
        self.assertEqual(preview.bounding_box()["y"], 0)
        page.keyboard.up("Shift")
        self.assertEqual(preview.bounding_box()["y"], 167)
        self.assertEqual(preview.bounding_box()["width"], 297)

    def test_shift_before_hover_and_dismissal_do_not_stick(self):
        page = self.gallery()
        page.set_viewport_size({"width": 1080, "height": 1920})
        target = page.locator("#thumbs-grid a").nth(4)
        preview = page.locator(PREVIEW)
        page.keyboard.down("Shift")
        target.hover()
        self.assertEqual(preview.bounding_box()["height"], 1920)
        self.assertEqual(preview.evaluate("img => img.naturalWidth"), 1600)
        page.keyboard.up("Shift")
        normal = preview.bounding_box()
        self.assertEqual((normal["width"], normal["height"], normal["y"]), (594, 891, 515))
        page.keyboard.down("Shift")
        self.assertEqual(preview.bounding_box()["height"], 1920)
        self.assertEqual(self.originals, ["/original/7/5"])
        self.assertFalse(self.previews)
        page.evaluate("window.dispatchEvent(new Event('blur'))")
        preview.wait_for(state="hidden")
        page.keyboard.up("Shift")
        page.mouse.move(0, 0)
        target.hover()
        self.assertEqual(preview.bounding_box(), normal)
        self.assertFalse(self.errors)

    def test_ultrawide_caps_landscape_and_shift_restores_full_width(self):
        page = self.gallery()
        page.route("**/original/7/5?*", lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="2400" height="1600"/>'))
        page.route("**/thumb/7/5?w=512*", lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="800"/>'))
        target = page.locator("#thumbs-grid a").nth(4)
        preview = page.locator(PREVIEW)
        for width in (2520, 3840):
            page.set_viewport_size({"width": width, "height": 1080})
            target.hover(position={"x": 12, "y": 12})
            normal = preview.bounding_box()
            self.assertEqual((normal["width"], normal["height"]), (1134, 756))
            self.assertLessEqual(normal["x"] + normal["width"], target.bounding_box()["x"])
            target.hover(position={"x": 32, "y": 12})
            self.assertEqual(preview.bounding_box(), normal)
            page.keyboard.down("Shift")
            page.locator(".hover-zoom-window img[src*='/original/']").wait_for()
            full = preview.bounding_box()
            self.assertEqual((full["x"], full["width"]), (0, width))
            page.keyboard.up("Shift")
            self.assertEqual(preview.bounding_box(), normal)
            page.mouse.move(0, 0)
            preview.wait_for(state="hidden")

    def test_landscape_fills_width_and_only_follows_y(self):
        page = self.gallery()

        def landscape(route):
            route.fulfill(content_type="image/svg+xml",
                          body='<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="500"/>')

        page.route("**/cover/og", landscape)
        page.route("**/thumb/7/1?w=512*", landscape)
        preview = page.locator(PREVIEW)
        for selector in ("#detailcover", "#thumbs-grid a"):
            target = page.locator(selector).first
            target.hover(position={"x": 12, "y": 12})
            first = preview.bounding_box()
            if selector == "#detailcover":
                self.assertEqual((first["x"], first["width"], first["height"]), (0, 1200, 500))
            else:
                self.assertLessEqual(first["x"] + first["width"], target.bounding_box()["x"])
                self.assertAlmostEqual(first["width"] * 500 / 1200, first["height"], delta=1)
            target.hover(position={"x": 32, "y": 12})
            self.assertEqual(preview.bounding_box(), first)
            target.hover(position={"x": 32, "y": 32})
            self.assertEqual(preview.bounding_box(), dict(first, y=first["y"] + 20))

    def test_tall_spread_can_pan_from_top_to_bottom(self):
        page = self.gallery()
        page.route("**/original/7/1?*", lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="2400" height="1920"/>'))
        page.route("**/thumb/7/1?w=512*", lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="960"/>'))
        target = page.locator("#thumbs-grid a").first
        target.hover(position={"x": 10, "y": 2})
        preview = page.locator(PREVIEW)
        self.assertLessEqual(preview.bounding_box()["width"], target.bounding_box()["x"])
        page.keyboard.down("Shift")
        page.locator(".hover-zoom-window img[src*='/original/']").wait_for()
        self.assertEqual(preview.bounding_box(), dict(x=0, y=0, width=1200, height=960))
        target.hover(position={"x": 10, "y": target.bounding_box()["height"] - 2})
        self.assertEqual(preview.bounding_box(), dict(x=0, y=-160, width=1200, height=960))

    def test_shift_upgrades_in_place_then_reuses_the_original(self):
        page = self.gallery()
        page.locator("#thumbs-next").click()
        page.locator("#thumbs-grid a").first.hover()
        preview = page.locator(PREVIEW)
        normal = preview.bounding_box()
        self.assertFalse(self.originals)
        pending = []
        page.route("**/original/7/25?c=123-v2n", lambda route: pending.append(route))
        with page.expect_request("**/original/7/25?c=123-v2n"):
            page.keyboard.down("Shift")
        enlarged = preview.bounding_box()
        self.assertEqual(preview.evaluate("img => img.naturalWidth"), 512)
        pending[0].fulfill(content_type="image/svg+xml",
                           body='<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="2404"/>')
        page.wait_for_function("() => document.querySelector('.hover-zoom-window img')?.naturalWidth === 1600")
        self.assertEqual(preview.bounding_box(), enlarged)
        page.keyboard.up("Shift")
        self.assertEqual(preview.bounding_box(), normal)
        page.keyboard.down("Shift")
        self.assertEqual(preview.evaluate("img => img.naturalWidth"), 1600)
        self.assertEqual(len(pending), 1)
        self.assertEqual(self.previews, ["/thumb/7/25"])
        self.assertFalse(self.errors)

    def test_release_or_move_while_original_is_pending(self):
        page = self.gallery()
        links = page.locator("#thumbs-grid a")
        preview = page.locator(PREVIEW)
        pending = []
        page.route("**/original/7/1?*", lambda route: pending.append(route))
        links.first.hover()
        normal = preview.bounding_box()
        with page.expect_request("**/original/7/1?*"):
            page.keyboard.down("Shift")
        page.keyboard.up("Shift")
        pending[0].fulfill(content_type="image/svg+xml",
                           body='<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="800"/>')
        self.assertEqual(preview.bounding_box(), normal)
        self.assertIn("/thumb/7/1?", preview.get_attribute("src"))
        page.route("**/original/7/3?*", lambda route: pending.append(route))
        links.nth(2).hover()
        self.assertIn("/thumb/7/3?", preview.get_attribute("src"))
        with page.expect_request("**/original/7/3?*"):
            page.keyboard.down("Shift")
        links.nth(1).hover()
        self.assertIn("/original/7/2?", preview.get_attribute("src"))
        pending[1].abort()
        self.assertIn("/original/7/2?", preview.get_attribute("src"))
        self.assertFalse(self.errors)

    def test_unavailable_original_falls_back_to_preview(self):
        page = self.gallery()
        page.route("**/original/**", lambda route: route.fulfill(status=404, body=""))
        page.keyboard.down("Shift")
        page.locator("#thumbs-grid a").first.hover()
        self.assertIn("/thumb/7/1?w=512", page.locator(PREVIEW).get_attribute("src"))
        self.assertFalse(self.errors)

    def test_cover_and_paginated_previews_keep_page_links(self):
        page = self.gallery()
        preview = page.locator(PREVIEW)
        page.locator("#detailcover").hover()
        self.assertTrue(preview.get_attribute("src").endswith("/cover/og"))
        self.assertFalse(self.previews)
        page.locator("#thumbs-grid a").nth(5).hover()
        self.assertTrue(preview.get_attribute("src").endswith("/thumb/7/6?w=512&c=123-v2n"))
        self.assertEqual(self.previews, ["/thumb/7/6"])
        box = preview.bounding_box()
        self.assertGreater(box["width"], 160)
        self.assertLessEqual(box["x"] + box["width"], 1200)
        self.assertLessEqual(box["y"] + box["height"], 800)
        page.mouse.move(0, 0)
        preview.wait_for(state="hidden")
        page.locator("#thumbs-next").click()
        link = page.locator("#thumbs-grid a").first
        link.hover()
        self.assertTrue(preview.get_attribute("src").endswith("/thumb/7/25?w=512&c=123-v2n"))
        link.click()
        page.wait_for_url(URL + "read/7/cbz?p=25")
        self.assertFalse(self.errors)

    def test_late_response_cannot_replace_a_newer_preview(self):
        page = self.gallery()
        pending = []
        page.route("**/thumb/7/1?w=512*", lambda route: pending.append(route))
        links = page.locator("#thumbs-grid a")
        with page.expect_request("**/thumb/7/1?w=512*"):
            links.first.hover()
        links.nth(1).hover()
        preview = page.locator(PREVIEW)
        self.assertIn("/thumb/7/2?", preview.get_attribute("src"))
        pending[0].fulfill(content_type="image/svg+xml",
                           body='<svg xmlns="http://www.w3.org/2000/svg" width="512" height="300"/>')
        # Let any late image load and paint callbacks run before checking again.
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        self.assertIn("/thumb/7/2?", preview.get_attribute("src"))
        page.keyboard.press("Escape")
        preview.wait_for(state="hidden")

    def test_same_tab_reader_fills_viewport_when_fullscreen_is_denied(self):
        for caliblur in (False, True):
            with self.subTest(caliblur=caliblur):
                page = self.gallery()
                if not caliblur:
                    page.locator('link[href$="caliBlur_override.css"]').evaluate("link => link.disabled = true")
                # Opt an unrelated reader into the legacy same-tab overlay.
                link = page.locator("#readbtn")
                self.assertIsNone(link.get_attribute("target"))
                link.evaluate("a => { a.removeAttribute('data-comic-reader'); a.href = '/read/7/pdf'; }")
                page.evaluate("""() => {
                    window.fullscreenAttempts = 0;
                    document.documentElement.requestFullscreen = () => {
                        window.fullscreenAttempts++;
                        return Promise.reject(new Error("Fullscreen denied"));
                    };
                }""")
                link.click()
                frame = page.locator(".reader-overlay iframe")
                self.assertEqual(frame.bounding_box(), dict(x=0, y=0, width=1200, height=800))
                self.assertEqual(page.evaluate("window.fullscreenAttempts"), 1)
                page.locator(".reader-close").click()
                frame.wait_for(state="detached")
                self.assertFalse(self.errors)

    def test_only_next_visible_preview_is_warmed_and_reused(self):
        page = self.gallery()
        links = page.locator("#thumbs-grid a")
        links.first.hover()
        preview = page.locator(PREVIEW)
        preview.wait_for()
        page.wait_for_timeout(550)
        self.assertEqual(self.previews, ["/thumb/7/1", "/thumb/7/2"])
        links.nth(1).hover()
        page.wait_for_function("document.querySelector('.hover-zoom-window img')?.src.includes('/thumb/7/2?')")
        self.assertEqual(self.previews.count("/thumb/7/2"), 1)
        self.assertFalse(self.originals)
        self.assertFalse(self.errors)

    def test_data_saver_disables_speculative_previews(self):
        page = self.gallery()
        page.evaluate("Object.defineProperty(navigator, 'connection', {value:{saveData:true}})")
        page.locator("#thumbs-grid a").first.hover()
        page.locator(PREVIEW).wait_for()
        page.wait_for_timeout(550)
        self.assertEqual(self.previews, ["/thumb/7/1"])
        self.assertFalse(self.originals)

    def test_touch_opens_page_directly(self):
        page = self.gallery(touch=True)
        page.locator("#thumbs-grid a").nth(1).tap()
        page.wait_for_url(URL + "read/7/cbz?p=2")
        self.assertFalse(self.errors)
        self.assertFalse(self.previews)

    def test_only_comic_format_links_default_to_current_tab(self):
        page = self.gallery()
        page.set_content(detail_fragment(["pdf", "epub", "cbz", "CBR", "cbt"]))
        formats = page.locator('ul[aria-labelledby="read-in-browser"] a')
        self.assertEqual(formats.evaluate_all("links => links.map(a => a.target)"),
                         ["_blank", "_blank", "", "", ""])
        self.assertEqual(page.locator("a[data-comic-reader]").count(), 3)

    def test_read_and_page_links_stay_in_tab_and_restore_gallery(self):
        page = self.gallery(touch=True)
        page.set_viewport_size({"width": 834, "height": 440})
        page.locator("#readbtn").tap()
        page.wait_for_url(URL + "read/7/cbz")
        page.go_back()
        page.locator("#thumbs-next").tap()
        link = page.locator("#thumbs-grid a").nth(1)
        link.scroll_into_view_if_needed()
        top = page.evaluate("scrollY")
        self.assertGreater(top, 0)
        link.tap()
        page.wait_for_url(URL + "read/7/cbz?p=26")
        page.go_back()
        page.locator('#thumbs-grid a[data-page="26"]').wait_for()
        page.wait_for_function("y => Math.abs(scrollY - y) <= 1", arg=top)
        self.assertEqual(len(page.context.pages), 1)
        self.assertFalse(self.errors)
