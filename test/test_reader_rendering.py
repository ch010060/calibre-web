"""Isolated browser regressions for Kthoom. No Calibre library or login required.

Run with Flask, Pillow, Playwright and a local Chrome installation:
python -m unittest discover -s test -p test_reader_rendering.py
"""
import io
import threading
import unittest
import zipfile
from pathlib import Path

from flask import Flask, render_template, request, send_file
from PIL import Image
from werkzeug.serving import make_server, WSGIRequestHandler

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


def sample_book(broken_page=None):
    """Repeating monochrome screen, black stroke, white margin and a colour page."""
    source = Image.frombytes("L", (800, 1200), bytes(
        0 if x < 12 or (x < 600 and (x // 2 + y // 2) % 2) else 255
        for y in range(1200) for x in range(800)
    ))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("__MACOSX/._00.png", b"metadata")
        archive.writestr("._00.png", b"metadata")
        for index in range(12):
            img = source.copy() if index else Image.new("RGB", source.size, "#975140")
            data = io.BytesIO()
            img.save(data, "PNG", compress_level=0)
            archive.writestr(f"{index:02}.png", b"broken" if index == broken_page else data.getvalue())
    return stream.getvalue()


def fixture(book, bookmarks):
    root = Path(__file__).resolve().parents[1] / "cps"
    app = Flask(__name__, template_folder=str(root / "templates"), static_folder=str(root / "static"))
    app.jinja_env.filters["shortentitle"] = str

    @app.route("/")
    def reader():
        def url(endpoint, **values):
            if endpoint == "static":
                return "/static/" + values["filename"] + "?q=test"
            if endpoint == "web.get_comic_book":
                return "/comic/0"
            return "/" + endpoint

        return render_template(
            "readcbr.html", title="Regression", comicfile="1", extension="cbz", reader_thumbs=True,
            bookmark=None, g={"user": {"is_authenticated": False}}, url_for=url, _=str,
            csrf_token=lambda: "",
        ), {"Permissions-Policy": "fullscreen=()"}

    @app.route("/web.serve_book")
    def serve():
        return send_file(io.BytesIO(book), mimetype="application/zip", conditional=True)

    @app.route("/web.set_bookmark", methods=["POST"])
    def bookmark():
        bookmarks.append(int(request.form["bookmark"]))
        return "", 204

    @app.route("/web.toggle_read", methods=["POST"])
    def read():
        return "", 204

    return app


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ReaderRenderingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bookmarks = []
        app = fixture(sample_book(), cls.bookmarks)
        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler)
        cls.addClassCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/"
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_reader(self, fallback=False):
        self.bookmarks.clear()
        self.errors = []
        page = self.browser.new_page(viewport={"width": 960, "height": 600}, device_scale_factor=1.25)
        self.addCleanup(page.close)
        page.set_default_timeout(6000)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        if fallback:
            page.add_init_script("window.createImageBitmap = window.OffscreenCanvas = window.DecompressionStream = undefined")
        page.add_init_script("""
            if (!localStorage.kthoomSettings) localStorage.kthoomSettings = JSON.stringify({
                direction: 1, prefetch: 0, autoFullscreen: 1
            });
        """)
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        return page

    def test_direct_reader_escape_replaces_reader_with_gallery(self):
        page = self.open_reader()
        page.route("**/web.show_book", lambda route: route.fulfill(body="Gallery", content_type="text/html"))
        page.keyboard.press("Escape")
        page.wait_for_url(self.url + "web.show_book")
        self.assertEqual(page.evaluate("sessionStorage.getItem('comic-page:1')"), "1")
        self.assertFalse(self.errors)

    def test_gallery_back_and_escape_do_not_duplicate_history(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(6000)
        gallery = self.url + "web.show_book"
        page.route(gallery, lambda route: route.fulfill(body='<a href="/?p=3">Read</a>', content_type="text/html"))
        page.goto(gallery)
        page.evaluate("history.replaceState({origin: 'gallery'}, '')")
        initial_length = page.evaluate("history.length")
        for action in ("back", "escape"):
            page.locator("a").click()
            page.wait_for_function("window.__kthoomRenderStats?.committedPage === 2")
            if action == "back":
                page.mouse.move(200, 4)
                page.locator("#closeTab").click()
            else:
                page.keyboard.press("Escape")
            page.wait_for_url(gallery)
            self.assertEqual(page.evaluate("history.state"), {"origin": "gallery"})
            self.assertEqual(page.evaluate("history.length"), initial_length + 1)
            self.assertEqual(page.evaluate("sessionStorage.getItem('comic-page:1')"), "3")

    def test_escape_reopens_same_book_modal_on_search_results(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        listing = self.url + "search?q=book"
        html = """<!doctype html>
            <link rel="stylesheet" href="/static/css/libs/bootstrap.min.css">
            <div class="has-suggestions"></div>
            <a href="/web.show_book" data-target="#bookDetailsModal" data-toggle="modal" data-remote="false">Book</a>
            <div class="modal" id="bookDetailsModal">
              <div class="modal-dialog"><div class="modal-body"></div></div>
            </div>
            <script src="/static/js/libs/jquery.min.js"></script>
            <script src="/static/js/libs/bootstrap.min.js"></script>
            <script>$.fn.isotope = $.fn.uploadprogress = function() { return this; };</script>
            <script src="/static/js/main.js"></script>"""
        page.route(listing, lambda route: route.fulfill(body=html, content_type="text/html"))
        page.route(self.url + "web.show_book", lambda route: route.fulfill(
            body='<div id="thumbs-grid"><a href="/?p=4">Page four</a></div>', content_type="text/html"))
        page.goto(listing)
        page.locator('a[data-target]').click()
        page.locator("#thumbs-grid a").click()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 3")
        page.keyboard.press("Escape")
        page.wait_for_url(listing)
        page.locator("#bookDetailsModal #thumbs-grid a").wait_for()
        self.assertFalse(errors)

    def test_fast_independent_clicks_and_hidden_toc(self):
        page = self.open_reader()
        page.evaluate("""() => {
            window.settingsWrites = 0;
            const save = kthoom.saveSettings;
            kthoom.saveSettings = () => { settingsWrites++; save(); };
        }""")
        box = page.locator(".mainImage:not(.hide)").bounding_box()
        for _ in range(8):
            page.mouse.click(box["x"] + box["width"] / 4, box["y"] + box["height"] / 2)
        self.assertEqual(page.evaluate("currentImage"), 8)
        page.wait_for_function("kthoomRenderStats.committedPage === 8")
        self.assertEqual(page.evaluate("settingsWrites"), 0)
        self.assertEqual(page.locator("#thumbnails a.active").get_attribute("data-page"), "9")
        self.assertFalse(page.evaluate("$('#tocView').is(':animated')"))
        page.keyboard.press("ArrowRight")
        page.wait_for_function("kthoomRenderStats.committedPage === 7")
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.wait_for_function("!document.body.classList.contains('pseudo-fullscreen')")
        page.mouse.move(200, 4)
        page.locator("#slider").click()
        page.wait_for_function("document.querySelector('#sidebar.open a.active')?.dataset.page === '8'")
        self.assertFalse(self.errors)

    def test_touch_taps_do_not_also_flip_on_compatibility_click(self):
        page = self.browser.new_page(viewport={"width": 960, "height": 600}, has_touch=True)
        self.addCleanup(page.close)
        page.add_init_script("localStorage.kthoomSettings = JSON.stringify({direction:0, autoFullscreen:1})")
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        box = page.locator(".mainImage:not(.hide)").bounding_box()
        for i in range(4):
            page.touchscreen.tap(box["x"] + box["width"] * .75, box["y"] + box["height"] / 2)
            self.assertEqual(page.evaluate("currentImage"), i + 1)
        page.wait_for_function("kthoomRenderStats.committedPage === 4")

    def test_phone_swipe_reaches_reader_beneath_legacy_arrow_regions(self):
        page = self.browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        page.add_init_script("localStorage.kthoomSettings = JSON.stringify({direction:0, arrow:1, autoFullscreen:0})")
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        self.assertEqual(page.evaluate("getComputedStyle(titlebar).opacity"), "0")
        page.touchscreen.tap(245, 375)
        page.locator("#titlebar.controls-visible").wait_for()
        page.touchscreen.tap(245, 375)
        self.assertEqual(page.evaluate("currentImage"), 0)
        cdp = page.context.new_cdp_session(page)
        for i in range(11):
            cdp.send("Input.dispatchTouchEvent", {
                "type": "touchMove" if i else "touchStart",
                "touchPoints": [{"x": 300 - i * 24, "y": 375}],
            })
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        self.assertFalse(page.locator("#titlebar.controls-visible").count())

    def test_reader_tour_replays_and_closes_without_turning_or_exiting(self):
        page = self.open_reader()
        page.goto(self.url + "?p=3")
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 2")
        for selector in ("#titlebar", "#reader-navigation"):
            self.assertEqual(page.locator(selector).evaluate("el => getComputedStyle(el).opacity"), "0")
        for finish in ("escape", "complete"):
            page.mouse.click(480, 300)
            page.locator("#reader-help").click()
            page.locator("#operation-tour[open]").wait_for()
            page.locator("[data-tour-center]").click()
            page.wait_for_function("getComputedStyle(titlebar).opacity === '1'")
            if finish == "escape":
                page.keyboard.press("Escape")
            else:
                page.keyboard.press("ArrowRight")
                page.keyboard.press("ArrowRight")
                self.assertEqual(page.locator(".ot-count").inner_text(), "4 / 4")
                page.locator("[data-tour-next]").click()
            page.wait_for_function("getComputedStyle(titlebar).opacity === '0'")
            self.assertFalse(page.locator("#operation-tour").is_visible())
            self.assertEqual(page.evaluate("document.activeElement.id"), "mainContent")
            self.assertEqual(page.evaluate("[currentImage, savedPage]"), [2, 2])
        self.assertFalse(self.errors)

    def test_center_taps_toggle_once_without_a_render_or_bookmark(self):
        for mode in (0, 2, 1):
            with self.subTest(mode=mode):
                page = self.browser.new_page(viewport={"width": 960, "height": 600}, has_touch=True)
                self.addCleanup(page.close)
                page.set_default_timeout(5000)
                page.add_init_script("""localStorage.kthoomSettings = JSON.stringify({
                    direction:1, autoFullscreen:1, prefetch:0, pageDisplay:%d
                })""" % mode)
                page.goto(self.url)
                page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
                self.assertEqual(page.evaluate("settings.pageDisplay"), mode)
                page.evaluate("toggleReaderControls(false)")
                before = page.evaluate("[currentImage, savedPage, kthoomRenderStats.commits]")
                # In a spread the binding is the center, not the center of each leaf.
                for x, visible in ((475, True), (485, False)):
                    page.touchscreen.tap(x, 310)
                    self.assertEqual(page.evaluate("titlebar.classList.contains('controls-visible')"), visible)
                    self.assertEqual(page.evaluate("[currentImage, savedPage, kthoomRenderStats.commits]"), before)
                if mode != 1:
                    page.touchscreen.tap(365 if mode == 0 else 220, 220)
                    self.assertEqual(page.evaluate("currentImage"), 1 if mode == 0 else 2)

    def test_rotated_mouse_uses_visible_page_in_both_display_modes(self):
        page = self.open_reader()
        page.keyboard.press("r")
        page.wait_for_function("pageSlots[0].__kthoomRender?.rotateTimes === 1")
        page.evaluate("toggleReaderControls(false)")
        page.mouse.click(480, 300)
        self.assertTrue(page.evaluate("titlebar.classList.contains('controls-visible')"))
        self.assertEqual(page.evaluate("currentImage"), 0)
        page.mouse.click(480, 140)
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        page.evaluate("document.getElementById('fullscreen').click()")
        page.wait_for_function("!document.documentElement.classList.contains('reader-fullscreen')")
        page.evaluate("toggleReaderControls(false)")
        page.locator(".mainImage:not(.hide)").click()
        self.assertEqual(page.evaluate("currentImage"), 1)
        self.assertTrue(page.locator("#titlebar.controls-visible").count())
        self.assertFalse(self.errors)

    def test_rar_decoder_failure_switches_to_abortable_image_requests(self):
        page = self.open_reader()
        requests = []

        def serve_entry(route):
            requests.append(route.request.headers["x-comic-entry"])
            route.fulfill(body=b"image", content_type="image/jpeg")

        page.route("**/comic/*", serve_entry)
        result = page.evaluate("""async () => {
            let local = 0;
            const entries = ["1.jpg", "2 章.jpg", "3.SVG", "10.jpg"].map(name => ({
                name, readData(cb) {
                    local++;
                    if (name === "1.jpg") cb(new ArrayBuffer(1));
                    else if (name === "3.SVG") cb(new ArrayBuffer(3));
                    else cb(null, new Error("RAR extraction failed"));
                }
            }));
            addRarFallback(entries);
            const read = (i, signal) => new Promise(resolve => entries[i].readData(
                (data, error) => resolve(error ? -1 : data.byteLength), signal));
            const controller = new AbortController();
            controller.abort();
            return [await read(0), await read(1), await read(2), await read(3), await read(3, controller.signal), local];
        }""")
        self.assertEqual(result, [1, 5, 3, 5, -1, 3])
        self.assertEqual(requests, ["2%20%E7%AB%A0.jpg", "10.jpg"])

    def test_filter_dimensions_persistence_and_preload(self):
        page = self.open_reader()
        self.assertEqual(page.evaluate("pageSlots[0].__kthoomRender.tiles"), 0)
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        self.assertTrue(page.evaluate("pageSlots[1].__kthoomRender.worker"))
        self.assertGreater(page.evaluate("pageSlots[1].__kthoomRender.tiles"), 0)
        self.assertEqual(page.evaluate("pageSlots[1].height"), 750)
        self.assertFalse(page.evaluate("thumbnailReady.some(Boolean)"))
        page.evaluate("document.querySelector('#descreen').click()")
        page.wait_for_function("pageSlots[1].__kthoomRender.descreen === false")
        self.assertEqual(page.evaluate("pageSlots[1].__kthoomRender.tiles"), 0)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        self.assertFalse(page.evaluate("settings.descreen"))
        page.evaluate("""() => {
            const el = document.getElementById('prefetch');
            el.value = 1;
            el.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        page.wait_for_function("kthoomRenderStats.prefetchPrepared === 1")
        self.assertFalse(page.evaluate("thumbnailReady.some(Boolean)"))
        self.assertFalse(self.errors)

    def test_touch_reveals_the_hidden_bar_without_following_its_back_link(self):
        page = self.browser.new_page(viewport={"width": 834, "height": 1210}, has_touch=True)
        self.addCleanup(page.close)
        page.set_default_timeout(6000)
        page.add_init_script("localStorage.kthoomSettings = JSON.stringify({autoFullscreen:1, prefetch:0})")
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.wait_for_function("getComputedStyle(titlebar).opacity === '0'")
        box = page.locator("#closeTab").bounding_box()
        page.touchscreen.tap(box["x"] + 16, box["y"] + 16)
        page.wait_for_function("getComputedStyle(titlebar).opacity === '1'")
        self.assertEqual(page.url, self.url)
        self.assertEqual(page.evaluate("currentImage"), 0)
        page.locator("#setting").tap()
        page.locator("#settings-modal.md-show").wait_for()

    def test_immersive_controls_hide_without_changing_the_canvas(self):
        page = self.open_reader()
        page.wait_for_function("getComputedStyle(titlebar).opacity === '0'")
        self.assertEqual(page.locator("#reader-page").text_content(), "1 / 12")
        page.evaluate("window.renderCount = kthoomRenderStats.renderSamples.length")
        page.mouse.move(310, 2)
        page.wait_for_function("getComputedStyle(titlebar).opacity === '1'")
        for control in ("#closeTab", "#slider", "#setting", "#fullscreen"):
            box = page.locator(control).bounding_box()
            self.assertLess(box["y"], 15)
            self.assertGreaterEqual(min(box["width"], box["height"]), 48)
        page.mouse.move(300, 300)
        page.evaluate("toggleReaderControls(false)")
        page.wait_for_function("getComputedStyle(titlebar).opacity === '0'")
        page.keyboard.press("Shift+Tab")
        page.wait_for_function("getComputedStyle(titlebar).opacity === '1'")
        self.assertEqual(page.evaluate("document.activeElement.id"), "fullscreen")
        self.assertEqual(page.evaluate("mainContent.getBoundingClientRect().top"), 0)
        self.assertTrue(page.evaluate("kthoomRenderStats.renderSamples.length === renderCount"))
        self.assertFalse(self.errors)

    def test_immersive_controls_open_the_toc_and_settings_above_the_page(self):
        page = self.open_reader()
        page.mouse.move(200, 4)
        page.locator("#slider").click()
        page.locator("#sidebar.open #tocView").wait_for()
        page.locator("#slider").click()
        page.locator("#setting").click()
        page.locator("#settings-modal .closer").click()
        page.locator("#settings-modal").wait_for(state="hidden")
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        self.assertEqual(page.locator("#reader-page").text_content(), "2 / 12")
        self.assertEqual(page.evaluate("pageSlots[1].height"), 750)
        self.assertFalse(self.errors)

    def test_immersive_keyboard_controls_and_toc_selection(self):
        page = self.open_reader()
        page.locator("#fullscreen").focus()
        page.keyboard.press("Space")
        self.assertEqual(page.evaluate("currentImage"), 0)
        self.assertEqual(page.locator("#fullscreen").get_attribute("aria-pressed"), "false")
        page.mouse.move(200, 4)
        page.locator("#fullscreen").click()
        page.locator("#slider").click()
        page.locator("#thumbnails a[data-page='2']").click()
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        self.assertEqual(page.locator("#slider").get_attribute("aria-expanded"), "false")
        self.assertEqual(page.evaluate("document.activeElement.id"), "mainContent")
        self.assertFalse(self.errors)

    def test_reader_reserves_top_safe_area_only_once(self):
        page = self.open_reader()
        status = page.locator('meta[name="apple-mobile-web-app-status-bar-style"]')
        self.assertEqual(status.get_attribute("content"), "default")
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.wait_for_function("!document.documentElement.classList.contains('reader-fullscreen')")
        bar = page.locator("#titlebar")
        back = page.locator("#closeTab")
        before = back.bounding_box()["y"]
        devtools = page.context.new_cdp_session(page)
        devtools.send("Emulation.setSafeAreaInsetsOverride", {"insets": {"top": 32, "topMax": 32}})
        page.wait_for_function("getComputedStyle(titlebar).paddingTop === '36px'")
        self.assertEqual(bar.bounding_box()["y"], 0)
        self.assertEqual(back.bounding_box()["y"], before + 32)
        self.assertEqual(page.locator("#mainContent").bounding_box()["y"], 0)
        self.assertFalse(self.errors)

    def test_browser_fullscreen_uses_the_entire_reader_and_restores_on_exit(self):
        page = self.open_reader()
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.wait_for_function("!document.documentElement.classList.contains('reader-fullscreen')")
        original = page.evaluate("pageSlots[0].height")
        # F11 changes the browser window state without a DOM fullscreen element.
        devtools = page.context.new_cdp_session(page)
        window = devtools.send("Browser.getWindowForTarget")["windowId"]
        devtools.send("Browser.setWindowBounds", {"windowId": window, "bounds": {"windowState": "fullscreen"}})
        page.wait_for_function("matchMedia('(display-mode: fullscreen)').matches")
        self.assertFalse(page.evaluate("!!document.fullscreenElement"))
        page.wait_for_function("pageSlots[0].height === 750 && mainContent.getBoundingClientRect().top === 0")
        self.assertEqual(page.locator("#fullscreen").get_attribute("aria-pressed"), "true")
        # On reload, auto fullscreen must yield to the existing browser mode.
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0 && pageSlots[0].height === 750")
        self.assertFalse(page.evaluate("document.body.classList.contains('pseudo-fullscreen')"))
        devtools.send("Browser.setWindowBounds", {"windowId": window, "bounds": {"windowState": "normal"}})
        page.wait_for_function("height => !document.documentElement.classList.contains('reader-fullscreen') && pageSlots[0].height === height", arg=original)
        self.assertEqual(page.locator("#fullscreen").get_attribute("aria-pressed"), "false")
        self.assertFalse(self.errors)

    def test_reader_fullscreen_button_tracks_dom_fullscreen_events(self):
        page = self.open_reader()
        page.evaluate("localStorage.kthoomSettings = JSON.stringify({autoFullscreen: 0})")
        # Headless Chrome can deny even a user-initiated fullscreen request.
        page.add_init_script("""
            document.addEventListener("DOMContentLoaded", () => {
                let element = null;
                Object.defineProperty(document, "fullscreenElement", {get: () => element});
                window.screenfull = {isEnabled: true, toggle: async () => {
                    element = element ? null : document.documentElement;
                    document.dispatchEvent(new Event("fullscreenchange"));
                }};
            });
        """)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        initial = page.evaluate("pageSlots[0].height")
        page.mouse.move(200, 4)
        page.locator("#fullscreen").click()
        page.wait_for_function("!!document.fullscreenElement && pageSlots[0].height === 750")
        self.assertEqual(page.locator("#fullscreen").get_attribute("aria-pressed"), "true")
        page.locator("#fullscreen").click()
        page.wait_for_function("h => !document.fullscreenElement && pageSlots[0].height === h", arg=initial)
        self.assertEqual(page.locator("#fullscreen").get_attribute("aria-pressed"), "false")
        self.assertFalse(self.errors)

    def test_near_native_resize_and_fullscreen_rejection(self):
        page = self.open_reader()
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        page.set_viewport_size({"width": 960, "height": 1037})
        page.wait_for_function("pageSlots[1].height === 1296")
        self.assertGreater(page.evaluate("pageSlots[1].__kthoomRender.tiles"), 0)
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.wait_for_function("!document.body.classList.contains('pseudo-fullscreen')")
        page.add_init_script("""
            document.addEventListener("DOMContentLoaded", () => {
                window.screenfull = {isEnabled: true, toggle: () => Promise.reject(new Error("denied"))};
                localStorage.kthoomSettings = JSON.stringify({autoFullscreen: 0});
            });
        """)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.wait_for_function("document.body.classList.contains('pseudo-fullscreen') && pageSlots[0].height === 1296")
        self.assertFalse(self.errors)

    def test_view_changes_reuse_encoded_page_without_refetch(self):
        page = self.open_reader()
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.evaluate("""() => {
            window.newFiles = 0;
            kthoom.ImageFile = class extends kthoom.ImageFile {
                constructor(file) { super(file); newFiles++; }
            };
        }""")
        page.keyboard.press("r")
        page.wait_for_function("pageSlots[0].__kthoomRender?.rotateTimes === 1")
        self.assertEqual(page.evaluate("newFiles"), 0)
        self.assertEqual([url for url in requests if "web.serve_book" in url], [])
        self.assertLessEqual(page.evaluate("kthoomRenderStats.cacheBytes"),
                             page.evaluate("kthoomRenderStats.cacheBudget"))
        self.assertFalse(self.errors)

    def test_cache_budget_override_is_local_and_keeps_tablet_canvas_limits(self):
        page = self.open_reader()
        page.add_init_script("""
            Object.defineProperty(navigator, 'deviceMemory', {value: undefined});
            Object.defineProperty(navigator, 'hardwareConcurrency', {value: 8});
            Object.defineProperty(navigator, 'platform', {value: 'MacIntel'});
            Object.defineProperty(navigator, 'maxTouchPoints', {value: 5});
            if (!sessionStorage.started) {
                sessionStorage.started = "1";
                localStorage.kthoomSettings = JSON.stringify({
                    cacheMiB: 1024, direction: 1, pageDisplay: 2, prefetch: 2
                });
            }
        """)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        self.assertEqual(page.evaluate("kthoomRenderStats.cacheBudget"), 128 << 20)
        self.assertEqual(page.locator("#cacheMiB").input_value(), "0")
        page.mouse.move(200, 4)
        page.locator("#setting").click()
        for choice, budget in [(128, 128), (512, 512), (0, 128), (256, 256)]:
            page.select_option("#cacheMiB", str(choice))
            self.assertEqual(page.evaluate("kthoomRenderStats.cacheBudget"), budget << 20)
            self.assertEqual(page.evaluate("JSON.parse(localStorage.kthoomSettings).cacheMiB"), choice)
            self.assertEqual(page.evaluate("getSafeCanvasLimits().edge"), 4096)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.prefetchPrepared >= 2")
        self.assertEqual(page.evaluate("kthoomRenderStats.cacheBudget"), 256 << 20)
        self.assertEqual(page.locator("#cacheMiB").input_value(), "256")
        self.assertEqual(page.evaluate("kthoomRenderStats.workerCount"), 2)
        self.assertFalse(self.errors)

    def test_ipad_warms_only_the_next_large_spread_without_changing_the_cache_limit(self):
        page = self.browser.new_page(viewport={"width": 1366, "height": 1024},
                                     device_scale_factor=2, has_touch=True, user_agent="iPad")
        self.addCleanup(page.close)
        page.set_default_timeout(6000)
        # Simulate a 34 MP tiled source without allocating several hundred MiB per CI run.
        renderer = Path(__file__).resolve().parents[1] / "cps/static/js/kthoom-renderer.js"
        script = renderer.read_text() + """
            const renderSmall = comicRenderer.render;
            window.borrowed = [];
            comicRenderer.render = async (job, file) => {
                const mode = new URLSearchParams(location.search).get('mode');
                if (job.limit > job.capacity.budget) {
                    borrowed.push([job.index, kthoomRenderStats.cacheBytes + kthoomRenderStats.inFlightBytes]);
                    if (mode === 'denied') throw new DOMException('Unavailable', 'CanvasAllocationError');
                }
                const canvas = await renderSmall(job, file);
                job.tiled = true;
                const large = mode === 'overrun' && job.index === 2;
                Object.assign(canvas.__kthoomRender, {naturalW: large ? 9000 : 4828, naturalH: 7024});
                return canvas;
            };
        """
        page.route("**/kthoom-renderer.js*", lambda route: route.fulfill(
            body=script, content_type="application/javascript"))
        page.add_init_script("""
            const query = new URLSearchParams(location.search);
            Object.defineProperty(navigator, "hardwareConcurrency", {value: query.get('mode') === 'small' ? 2 : 8});
            Object.defineProperty(navigator, "deviceMemory", {value: undefined});
            localStorage.kthoomSettings = JSON.stringify({
                cacheMiB: Number(query.get('cache')),
                pageDisplay: 2, prefetch: 5, direction: 1
            });
        """)
        for mode, decoded, borrowed in [("auto", 2, [2, 3]), ("manual", 0, []), ("small", 0, []),
                                       ("denied", 0, [2]), ("overrun", 1, [2])]:
            preference = 128 if mode == "manual" else 0
            page.goto(f"{self.url}?cache={preference}&mode={mode}")
            page.wait_for_function("n => window.__kthoomRenderStats?.prefetchBuffered === 5 - n", arg=decoded)
            self.assertEqual(page.evaluate("kthoomRenderStats.prefetchPrepared"), decoded)
            self.assertEqual(page.evaluate("kthoomRenderStats.cacheBudget"), (64 if mode == "denied" else 128) << 20)
            self.assertEqual(page.evaluate("kthoomRenderStats.workerCount"), 1)
            self.assertEqual(page.evaluate("borrowed.map(row => row[0])"), borrowed)
            self.assertTrue(page.evaluate("borrowed.every(row => row[1] <= 256 * 1048576)"))
            if mode == "overrun":
                self.assertGreater(page.evaluate("kthoomRenderStats.estimatedPeakBytes"), 256 << 20)
            page.keyboard.press("ArrowLeft")
            page.wait_for_function("kthoomRenderStats.committedPage === 2")
            self.assertEqual(page.evaluate("kthoomRenderStats.prefetchUsed"), decoded)
            if mode != "auto":
                page.wait_for_function("kthoomRenderStats.prefetchBuffered === 5")
                self.assertEqual(page.evaluate("borrowed.map(row => row[0])"), borrowed)
            self.assertLessEqual(page.evaluate("kthoomRenderStats.cacheBytes"), 128 << 20)
            self.assertEqual(page.evaluate("JSON.parse(localStorage.kthoomSettings).cacheMiB"), preference)

    def test_ipad_auto_recovers_from_canvas_failure_without_changing_window(self):
        page = self.open_reader()
        page.add_init_script("""
            Object.defineProperty(navigator, 'platform', {value: 'MacIntel'});
            Object.defineProperty(navigator, 'maxTouchPoints', {value: 5});
            Object.defineProperty(navigator, 'deviceMemory', {value: undefined});
            localStorage.kthoomSettings = JSON.stringify({cacheMiB: 0, prefetch: 5, direction: 1});
            const get = HTMLCanvasElement.prototype.getContext;
            HTMLCanvasElement.prototype.getContext = function(...args) {
                if (this.className === "mainImage" && !window.denied) {
                    window.denied = true;
                    return null;
                }
                return get.apply(this, args);
            };
        """)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.prefetchPrepared >= 5")
        self.assertEqual(page.evaluate("kthoomRenderStats.cacheBudget"), 64 << 20)
        self.assertEqual(page.evaluate("kthoomRenderStats.prefetchWindow"), 5)
        self.assertEqual(page.evaluate("JSON.parse(localStorage.kthoomSettings).cacheMiB"), 0)
        self.assertFalse(self.errors)

    def test_canvas_allocation_failure_limits_only_the_current_book(self):
        page = self.open_reader()
        page.add_init_script("""
            localStorage.kthoomSettings = JSON.stringify({cacheMiB: 512, prefetch: 0, direction: 1});
            const get = HTMLCanvasElement.prototype.getContext;
            HTMLCanvasElement.prototype.getContext = function(...args) {
                if (this.className === "mainImage" && !window.denied) {
                    window.denied = true;
                    return null;
                }
                return get.apply(this, args);
            };
        """)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        self.assertEqual(page.evaluate("kthoomRenderStats.cacheBudget"), 64 << 20)
        self.assertEqual(page.evaluate("JSON.parse(localStorage.kthoomSettings).cacheMiB"), 512)
        self.assertFalse(self.errors)

    def test_secondary_worker_unavailable_keeps_primary_usable(self):
        page = self.open_reader()
        page.add_init_script("""
            Object.defineProperty(navigator, 'deviceMemory', {value: 8});
            Object.defineProperty(navigator, 'hardwareConcurrency', {value: 8});
            const NativeWorker = window.Worker;
            window.workerCount = 0;
            window.Worker = class extends NativeWorker {
                constructor(url) {
                    if (++workerCount > 1) throw new Error("Worker limit");
                    super(url);
                }
            };
            localStorage.kthoomSettings = JSON.stringify({direction:1, pageDisplay:2, prefetch:2});
        """)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.prefetchPrepared >= 2")
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 2")
        self.assertTrue(page.evaluate("pageSlots[2].__kthoomRender.worker && pageSlots[3].__kthoomRender.worker"))
        self.assertEqual(page.evaluate("workerCount"), 2)
        self.assertFalse(self.errors)

    def test_spread_and_superseded_jumps(self):
        page = self.open_reader()
        page.evaluate("document.getElementById('twoPages').click()")
        page.wait_for_function("kthoomRenderStats.displayed.length === 2")
        frames = page.evaluate("""async () => {
            const sample = () => Array.from(document.querySelectorAll('.mainImage:not(.hide)'))
                .map(c => c.__kthoomRender && c.width > 1 ? c.__kthoomRender.pageIndex : -1);
            const seen = [sample()];
            for (const n of [7, 3, 11, 9]) document.querySelector('#thumbnails a[data-page="'+n+'"]').click();
            for (let i = 0; i < 150 && kthoomRenderStats.committedPage !== 8; i++) {
                await new Promise(resolve => requestAnimationFrame(resolve));
                seen.push(sample());
            }
            return seen;
        }""")
        self.assertEqual(frames[-1], [8, 9])
        self.assertTrue(all(pair in ([0, 1], [8, 9]) for pair in frames))
        self.assertLess(page.evaluate("pageSlots[9].offsetLeft"), page.evaluate("pageSlots[8].offsetLeft"))
        page.wait_for_load_state("networkidle")
        self.assertEqual(self.bookmarks, [0, 8])
        self.assertFalse(self.errors)

    def test_large_scan_tiles_cover_the_output_without_transparent_seams(self):
        page = self.open_reader()
        render = """async () => {
            const source = document.createElement('canvas');
            source.width = 8193;
            source.height = 2051;
            const pattern = document.createElement('canvas');
            pattern.width = pattern.height = 4;
            const ctx = pattern.getContext('2d');
            ctx.fillStyle = 'white';
            ctx.fillRect(0, 0, 4, 4);
            ctx.fillStyle = 'black';
            ctx.fillRect(0, 0, 2, 2);
            const input = source.getContext('2d');
            input.fillStyle = input.createPattern(pattern, 'repeat');
            input.fillRect(0, 0, source.width, source.height);
            const blob = await new Promise(resolve => source.toBlob(resolve));
            source.width = 0;
            const view = {...settings, width: 1200, height: 750, dpr: 1.25,
                rotation: 0, algorithm: 'auto'};
            const checks = [];
            for (const algorithm of ['auto', 'step']) {
                view.algorithm = algorithm;
                const canvas = await comicRenderer.render({index: 0, view}, {blob, mimeType: 'image/png'});
                const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height);
                const meta = canvas.__kthoomRender;
                const hash = await crypto.subtle.digest("SHA-256", pixels.data);
                checks.push([meta.worker, meta.algorithm, meta.tiles,
                    pixels.data.every((v, i) => i % 4 !== 3 || v === 255),
                    Array.from(new Uint8Array(hash)), meta.wasmBands]);
            }
            return checks;
        }"""
        accelerated = page.evaluate(render)
        page.route("**/kthoom-halftone.wasm*", lambda route: route.abort())
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        fallback = page.evaluate(render)
        self.assertEqual(len(accelerated), 2)
        self.assertEqual(len(fallback), 2)
        for row, js, method in zip(accelerated, fallback, ["tiled", "tiled-step"]):
            self.assertEqual(row[:2], [True, method])
            self.assertGreater(row[2], 0)
            self.assertTrue(row[3])
            self.assertGreater(row[5], 0)
            self.assertEqual(js[5], 0)
            self.assertEqual(row[:5], js[:5])
        self.assertEqual(page.evaluate("kthoomRenderStats.workerFallbacks"), 0)
        self.assertFalse(self.errors)

    def test_toc_opens_at_current_page_and_preserves_manual_scroll(self):
        page = self.open_reader()
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.evaluate("document.querySelector('#thumbnails a[data-page=\"7\"]').click()")
        page.wait_for_function("kthoomRenderStats.committedPage === 6")
        opened = page.evaluate("""() => {
            const original = window.fetch;
            let requested = false;
            window.fetch = (url, options) => {
                if (url === calibre.readerThumbsUrl) requested = true;
                return original(url, options);
            };
            document.querySelector('#slider').click();
            const toc = document.querySelector('#tocView');
            const item = toc.querySelector('a.active').getBoundingClientRect();
            const view = toc.getBoundingClientRect();
            return [document.activeElement.id, requested, item.top >= view.top && item.bottom <= view.bottom];
        }""")
        self.assertEqual(opened, ["tocView", True, True])
        page.wait_for_function("thumbnailReady[6]")
        self.assertFalse(page.evaluate("!!thumbnailReady[0]"))
        page.evaluate("document.querySelector('#tocView').scrollTop = 0")
        page.wait_for_function("thumbnailReady[0]")
        # Outlast the former delayed focus, scroll and second scroll animation.
        page.wait_for_timeout(950)
        self.assertEqual(page.evaluate("document.querySelector('#tocView').scrollTop"), 0)
        page.evaluate("document.querySelector('#slider').click()")
        self.assertEqual(page.evaluate("document.activeElement.id"), "mainContent")
        page.evaluate("document.querySelector('#slider').click()")
        self.assertGreater(page.evaluate("document.querySelector('#tocView').scrollTop"), 0)
        page.keyboard.press("ArrowRight")
        page.wait_for_function("kthoomRenderStats.committedPage === 5 && thumbnailReady[5]")
        self.assertFalse(self.errors)

    def test_toc_reserves_space_before_mixed_thumbnails_load(self):
        page = self.open_reader()
        page.evaluate("document.querySelector('#fullscreen').click()")
        images = {}
        for number, height in enumerate((80, 300, 160), 1):
            thumb = io.BytesIO()
            Image.new("RGB", (160, height), "#215230").save(thumb, "PNG")
            images[f"{self.url}web.reader_thumbnails?page={number}&v=test"] = thumb.getvalue()
        page.route("**/web.reader_thumbnails?*", lambda route: route.fulfill(
            content_type="image/png", body=images[route.request.url]))
        before = page.evaluate("""() => {
            const original = window.fetch;
            window.fetch = (url, options) => url === calibre.readerThumbsUrl ?
                new Promise(resolve => { window.returnIndex = resolve; }) : original(url, options);
            document.querySelector('#slider').click();
            window.tilePositions = () => Array.from(document.querySelectorAll('#thumbnails li'),
                li => [li.offsetTop, li.offsetHeight]);
            return tilePositions();
        }""")
        page.wait_for_function("typeof returnIndex === 'function'")
        page.evaluate("""() => returnIndex(new Response(JSON.stringify({
            names: ["00.png", "01.png", "02.png"], revision: "test"
        })))""")
        page.wait_for_function("thumbnailReady[0] && thumbnailReady[1] && thumbnailReady[2]")
        self.assertEqual(page.evaluate("tilePositions()"), before)
        self.assertEqual(page.evaluate("""Array.from(document.querySelectorAll('#thumbnails img'))
            .slice(0, 3).map(img => img.naturalHeight)"""), [80, 300, 160])
        self.assertFalse(self.errors)

    def test_visible_toc_uses_filename_order_and_falls_back_on_cache_miss(self):
        page = self.open_reader()
        requests = []
        thumb = io.BytesIO()
        Image.new("RGB", (160, 200), "#215230").save(thumb, "PNG")

        def cached(route):
            url = route.request.url
            requests.append(url)
            if "?" not in url:
                # Different sort order, plus metadata skipped by the ZIP reader.
                names = ["._00.png"] + [f"{i:02}.png" for i in reversed(range(12))]
                route.fulfill(json={"names": names, "revision": "v1"})
            elif "page=12&" in url:
                route.fulfill(status=204)
            else:
                route.fulfill(content_type="image/png", body=thumb.getvalue())

        page.route("**/web.reader_thumbnails*", cached)
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.mouse.move(200, 4)
        page.locator("#slider").click()
        page.wait_for_function("thumbnailReady[0] && thumbnailReady[1] && thumbnailReady[2]")
        first = page.locator("#thumbnails a[data-page='1'] img")
        self.assertIn("page=13&v=v1", first.get_attribute("src"))
        self.assertTrue(page.locator("#thumbnails a[data-page='2'] img")
                        .get_attribute("src").startswith("data:image/jpeg"))
        self.assertFalse(page.locator("#thumbnails a[data-page='12'] img").get_attribute("src"))
        page.evaluate("document.querySelector('#thumbnails a[data-page=\"12\"]').click()")
        page.wait_for_function("kthoomRenderStats.committedPage === 11 && thumbnailReady[11]")
        self.assertEqual(requests.count(self.url + "web.reader_thumbnails"), 1)
        self.assertFalse(self.errors)

    def test_closing_toc_before_manifest_returns_defers_images_until_reopen(self):
        page = self.open_reader()
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.evaluate("""() => {
            const original = window.fetch;
            window.fetch = (url, options) => url === calibre.readerThumbsUrl ?
                new Promise(resolve => { window.returnIndex = resolve; }) : original(url, options);
        }""")
        slider = page.locator("#slider")
        page.mouse.move(200, 4)
        slider.click()
        page.wait_for_function("typeof returnIndex === 'function'")
        slider.click()
        page.evaluate("""() => returnIndex(new Response(JSON.stringify({
            names: ["00.png"], revision: "test"
        })))""")
        page.evaluate("() => new Promise(requestAnimationFrame)")
        self.assertEqual(page.locator("#thumbnails img[src]").count(), 0)
        slider.click()
        page.wait_for_function("thumbnailReady[0]")
        self.assertFalse(self.errors)

    def test_bad_thumbnail_does_not_starve_later_pages(self):
        page = self.open_reader()
        damaged = sample_book(broken_page=1)
        page.route("**/web.serve_book", lambda route: route.fulfill(
            status=200, body=damaged, content_type="application/zip"))
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.evaluate("document.querySelector('#fullscreen').click()")
        page.evaluate("document.getElementById('slider').click()")
        page.wait_for_function("thumbnailReady[2]", timeout=2500)
        self.assertEqual(page.evaluate("kthoomRenderStats.objectUrlsCreated"), 1)
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("!document.getElementById('reader-retry').hidden")
        self.assertEqual(page.evaluate("kthoomRenderStats.committedPage"), 0)
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 2")
        self.assertFalse(self.errors)

    def test_visible_strip_page_survives_filter_change(self):
        page = self.open_reader()
        page.set_viewport_size({"width": 330, "height": 900})
        page.keyboard.press("o")
        page.wait_for_function("pageSlots[1].width > 1 && pageSlots[1].height === 619")
        self.assertTrue(page.evaluate("""() => {
            document.getElementById('descreen').click();
            return pageSlots[1].width > 1;
        }"""))
        page.wait_for_function("pageSlots[1].__kthoomRender?.descreen === false")
        self.assertFalse(self.errors)

    def test_browser_without_raw_deflate_uses_full_archive(self):
        page = self.open_reader()
        page.add_init_script("""
            window.DecompressionStream = class {
                constructor(format) {
                    if (format === "deflate-raw") throw new TypeError("Unsupported compression format");
                }
            };
        """)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        self.assertFalse(self.errors)

    def test_worker_decodes_blob_and_dpr_rearms_without_viewport_resize(self):
        page = self.open_reader()
        page.add_init_script("""
            window.createImageBitmap = () => Promise.reject(new Error("Unexpected main-thread decode"));
            const original = window.matchMedia.bind(window);
            window.matchMedia = query => {
                const media = original(query);
                if (query.startsWith("(resolution:")) window.dprQuery = media;
                return media;
            };
        """)
        page.reload()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        for ratio in [1, 1.5]:
            page.evaluate("""dpr => {
                Object.defineProperty(window, "devicePixelRatio", {configurable: true, value: dpr});
                window.dprQuery.dispatchEvent(new Event("change"));
            }""", ratio)
            page.wait_for_function("h => pageSlots[1].height === h", arg=600 * ratio)
            self.assertTrue(page.evaluate("pageSlots[1].__kthoomRender.worker"))
        self.assertEqual(page.evaluate("kthoomRenderStats.objectUrlsCreated"), 0)
        self.assertFalse(self.errors)

    def test_whole_file_and_object_url_fallback(self):
        page = self.open_reader(fallback=True)
        self.assertEqual(page.evaluate("totalImages"), 12)
        page.keyboard.press("ArrowLeft")
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        self.assertFalse(page.evaluate("pageSlots[1].__kthoomRender.worker"))
        self.assertGreater(page.evaluate("pageSlots[1].__kthoomRender.tiles"), 0)
        self.assertTrue(page.evaluate("kthoomRenderStats.objectUrlsCreated === kthoomRenderStats.objectUrlsRevoked"))
        self.assertFalse(self.errors)


if __name__ == "__main__":
    unittest.main()
