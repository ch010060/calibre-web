"""Comic entry, original navigation and history with isolated browser documents."""
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1] / "cps"
SITE = "https://library.test"
GALLERY = 'dialog[open] iframe[data-view="gallery"]'
READER = 'dialog[open] iframe[data-view="reader"]'
ASSETS = ("/static/js/comic-immersive.js", "/static/css/comic-immersive.css")


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ComicImmersiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.chrome = cls.pw.chromium.launch(channel="chrome")
        cls.addClassCleanup(cls.chrome.close)

    def library(self, browser=None, auto=True, init=None, slow=False):
        page = (browser or self.chrome).new_page(has_touch=bool(browser))
        self.addCleanup(page.close)
        page.set_default_timeout(3000)
        self.errors = []
        self.documents = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        layout = f"""<!doctype html>
            <link rel="stylesheet" href="{ASSETS[1]}">
            <script defer src="{ASSETS[0]}" data-account="7" data-auto="{int(auto)}"></script>"""
        pages = {
            "/": layout + """
                <body class="personal_home">
                <a href="/book/7" data-comic-gallery>Book</a>
                <a id="resume" href="/read/7/cbz?p=9">Continue</a>
                <div style="position:fixed;inset:40% 0 0">Library</div>
                <a id="epub" href="/read/8/epub">EPUB</a>""",
            "/read/8/epub": '<!doctype html><body class="epub">',
            "/book/7": layout + """
                <body class="book">
                <div class="plexBack"><a href="/">Back</a></div>
                <div class="home-btn"><a href="/" data-toggle="tooltip">Home</a></div>
                <a href="/book/8" data-hub-book>Related</a>
                <input id="state">
                <a data-comic-reader href="/read/7/cbz">Read</a>
                <div id="thumbs-grid"><a data-page="1" href="/read/7/cbz?p=1">Page</a></div>""",
            "/read/7/cbz": """<!doctype html><div id="mainContent">
                <button id="closeTab" onclick="parent.CalibreImmersive.back()">Close</button></div>""",
        }

        pages["/book/8"] = pages["/book/7"]
        if slow:
            pages["/book/7"] += '<img src="/slow">'

        def serve(route):
            url = urlsplit(route.request.url)
            if url.path == "/slow":
                self.slow = route
                return
            if url.path in ASSETS:
                return route.fulfill(path=ROOT / url.path[1:])
            if url.path in pages:
                self.documents.append(url.path)
                return route.fulfill(body=pages[url.path], content_type="text/html")
            route.abort()

        page.route("**/*", serve)
        if init:
            page.add_init_script(init)
        page.goto(SITE + "/")
        return page

    def roundtrip(self, page, touch=False, rejected=False):
        def press(element):
            element.tap() if touch else element.click()

        press(page.locator("[data-comic-gallery]"))
        page.wait_for_url(SITE + "/book/7")
        gallery = page.frame_locator(GALLERY)
        gallery.locator("#state").fill("preserve")
        self.assertFalse(page.evaluate("!!(window.attempted || document.fullscreenElement || document.webkitFullscreenElement)"))
        press(gallery.locator("[data-page]" if touch else "[data-comic-reader]"))
        page.wait_for_url(SITE + "/read/7/cbz" + ("?p=1" if touch else ""))
        if rejected:
            self.assertTrue(page.evaluate("window.attempted && !document.fullscreenElement"))
        else:
            page.wait_for_function("!!(document.fullscreenElement || document.webkitFullscreenElement)")
        close = page.frame_locator(READER).locator("#closeTab")
        close.wait_for()
        self.assertEqual(page.evaluate("!!(document.fullscreenElement || document.webkitFullscreenElement)"),
                         not rejected)
        press(close)
        page.wait_for_url(SITE + "/book/7")
        page.wait_for_function("!(document.fullscreenElement || document.webkitFullscreenElement)")
        self.assertEqual(gallery.locator("#state").input_value(), "preserve")
        press(gallery.locator(".plexBack a"))
        page.wait_for_url(SITE + "/")
        page.locator("dialog[open]").wait_for(state="hidden")
        page.wait_for_function("!(document.fullscreenElement || document.webkitFullscreenElement)")
        self.assertEqual(self.documents, ["/", "/book/7", "/read/7/cbz"])
        self.assertEqual(self.errors, [])

    def test_native_fullscreen(self):
        self.roundtrip(self.library())

    def test_gallery_requests_only_the_selected_versioned_cover_on_click(self):
        page = self.library()
        page.evaluate("""() => {
            const show = HTMLDialogElement.prototype.showModal;
            HTMLDialogElement.prototype.showModal = function () {
                window.openingGallery = this.isConnected && this.querySelector('iframe[data-view="gallery"][src]');
                return show.call(this);
            };
        }""")
        covers = []
        page.on("request", lambda req: covers.append(req.url) if "/cover/" in req.url else None)
        book = page.locator("[data-comic-gallery]")
        for src, save_data, warm in [
            (SITE + "/cover/7/md?c=revision", False, True),
            (SITE + "/cover/7/sm?c=mobile", True, False),
            (SITE + "/cover/8/md?c=other", False, False),
            (SITE + "/cover/7/md", False, False),
            ("https://other.test/cover/7/md?c=foreign", False, False),
            (SITE + "/cover/7/lg?c=large", False, False),
        ]:
            with self.subTest(src=src):
                covers.clear()
                book.evaluate("""(a, [src, saveData]) => {
                    Object.defineProperty(navigator, "connection", {value: {saveData}, configurable: true});
                    const img = new Image(80, 120);
                    img.src = src;
                    a.replaceChildren(img);
                }""", [src, save_data])
                book.hover()
                page.wait_for_function("document.querySelector('[data-comic-gallery] img').complete")
                self.assertEqual(covers, [src])
                book.click()
                page.frame_locator(GALLERY).locator("#state").wait_for()
                self.assertTrue(page.locator(GALLERY).evaluate(
                    "frame => frame === window.openingGallery && frame === document.activeElement"))
                self.assertEqual(covers, [src, SITE + "/cover/7/lg?c=revision"] if warm else [src])
                page.go_back()
                page.locator(GALLERY).wait_for(state="detached")
        self.assertEqual(self.errors, [])

    def check_home_link(self, browser=None):
        page = self.library(browser)
        page.evaluate("""() => {
            document.body.style.height = "3000px";
            document.querySelector("[data-comic-gallery]").style.position = "fixed";
            scrollTo(0, 500);
        }""")
        page.locator("[data-comic-gallery]").click()
        gallery = page.frame_locator(GALLERY)
        colors = page.locator(GALLERY).evaluate("""frame => [
            getComputedStyle(frame), getComputedStyle(frame.parentElement),
            getComputedStyle(frame.parentElement, "::backdrop")
        ].map(style => style.backgroundColor)""")
        self.assertEqual(colors, ["rgb(25, 26, 28)"] * 3)
        self.assertEqual(page.locator(GALLERY).evaluate("frame => getComputedStyle(frame).colorScheme"), "light")
        gallery.locator("[data-hub-book]").click()
        page.wait_for_url(SITE + "/book/8")
        self.assertFalse(gallery.locator(".home-btn a").evaluate("""link => {
            let intercepted;
            window.addEventListener("click", event => {
                intercepted = event.defaultPrevented;
                event.preventDefault();
            }, {once: true});
            link.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true, metaKey: true}));
            return intercepted;
        }"""))
        gallery.locator(".home-btn a").click()
        page.wait_for_url(SITE + "/")
        page.locator(GALLERY).wait_for(state="detached")
        self.assertEqual(self.documents, ["/", "/book/7", "/book/8"])
        self.assertEqual(page.evaluate("scrollY"), 500)
        page.go_forward()
        page.wait_for_url(SITE + "/book/7")
        gallery.locator(".home-btn a").click()
        page.wait_for_url(SITE + "/")
        self.assertEqual(self.documents.count("/"), 1)

        # A different source must navigate to Home only in the top document.
        page.goto(SITE + "/?sort=new")
        self.documents.clear()
        page.locator("[data-comic-gallery]").click()
        gallery.locator(".home-btn a").click()
        page.wait_for_url(SITE + "/")
        page.locator("[data-comic-gallery]").wait_for()
        self.assertEqual(self.documents, ["/book/7", "/"])
        self.assertEqual(self.errors, [])

    def test_gallery_home_link(self):
        self.check_home_link()

    def test_gallery_home_link_webkit(self):
        if not Path(self.pw.webkit.executable_path).exists():
            self.skipTest("Playwright WebKit is unavailable")
        browser = self.pw.webkit.launch()
        self.addCleanup(browser.close)
        self.check_home_link(browser)

    def test_reader_opens_before_gallery_images_finish(self):
        page = self.library(slow=True)
        page.locator("[data-comic-gallery]").click()
        gallery = page.frame_locator(GALLERY)
        gallery.locator("[data-page]").click()
        page.frame_locator(READER).locator("#closeTab").wait_for()
        self.slow.abort()
        self.assertTrue(page.evaluate("!!document.fullscreenElement"))
        self.assertEqual(self.documents, ["/", "/book/7", "/read/7/cbz"])

    def test_rendered_account_setting_and_comic_markers(self):
        from test_library_controls import library_page
        for section in ("newest", "search", "advsearch", "shelf", "discover"):
            with self.subTest(section=section):
                html = library_page(section=section, metadata=True, account=7,
                                    user_settings={"comic_reader": {"autoFullscreen": 1}})
                self.assertIn('data-account="7" data-auto="1"', html)
                self.assertIn("data-comic-gallery", html)
        self.assertNotIn("data-comic-gallery", library_page())
        self.assertIn('data-auto="0"', library_page())

    def test_preference_applies_on_next_open(self):
        page = self.library()
        page.locator("#resume").click()
        page.frame_locator(READER).locator("#closeTab").wait_for()
        page.evaluate("CalibreImmersive.preference(7, 0)")
        page.frame_locator(READER).locator("#closeTab").click()
        page.wait_for_url(SITE + "/")
        page.locator("[data-comic-gallery]").click()
        page.locator("body.book").wait_for()
        self.assertEqual(page.locator("dialog[open]").count(), 0)

    def test_existing_browser_fullscreen_survives_gallery_escape(self):
        page = self.library()
        cdp = page.context.new_cdp_session(page)
        window = cdp.send("Browser.getWindowForTarget")["windowId"]
        self.addCleanup(cdp.send, "Browser.setWindowBounds",
                        {"windowId": window, "bounds": {"windowState": "normal"}})
        cdp.send("Browser.setWindowBounds", {"windowId": window, "bounds": {"windowState": "fullscreen"}})
        page.wait_for_function('matchMedia("(display-mode: fullscreen)").matches')
        page.locator("[data-comic-gallery]").click()
        page.frame_locator(GALLERY).locator("#state").focus()
        self.assertFalse(page.evaluate("!!document.fullscreenElement"))
        page.keyboard.press("Escape")
        page.wait_for_url(SITE + "/")
        page.locator("dialog[open]").wait_for(state="hidden")
        self.assertEqual(cdp.send("Browser.getWindowForTarget")["bounds"]["windowState"], "fullscreen")
        self.assertEqual(self.errors, [])

    def test_resume_returns_directly_to_home(self):
        page = self.library()
        page.locator("#resume").click()
        page.wait_for_url(SITE + "/read/7/cbz?p=9")
        page.wait_for_function("!!document.fullscreenElement")
        page.frame_locator(READER).locator("#closeTab").click()
        page.wait_for_url(SITE + "/")
        page.wait_for_function("!document.fullscreenElement")
        self.assertEqual(self.documents, ["/", "/read/7/cbz"])
        self.assertEqual(self.errors, [])

    def test_epub_uses_normal_navigation(self):
        page = self.library()
        page.locator("#epub").click()
        page.locator("body.epub").wait_for(state="attached")
        self.assertFalse(page.evaluate("!!document.fullscreenElement"))
        self.assertEqual(self.errors, [])

    def test_webkit_touch_thumbnail(self):
        if not Path(self.pw.webkit.executable_path).exists():
            self.skipTest("Playwright WebKit is unavailable")
        browser = self.pw.webkit.launch()
        self.addCleanup(browser.close)
        self.roundtrip(self.library(browser), touch=True)

    def test_fullscreen_rejection_keeps_reader_usable(self):
        self.roundtrip(self.library(init="""Element.prototype.requestFullscreen = () => {
            window.attempted = true;
            return Promise.reject(new Error("Denied"));
        }"""), rejected=True)

    def test_history(self):
        page = self.library()
        page.locator("[data-comic-gallery]").click()
        page.frame_locator(GALLERY).locator("[data-page]").click()
        page.frame_locator(READER).locator("#closeTab").wait_for()
        for move, path, selector in [
            (page.go_back, "/book/7", GALLERY), (page.go_back, "/", "[data-comic-gallery]"),
            (page.go_forward, "/book/7", GALLERY), (page.go_forward, "/read/7/cbz?p=1", READER),
        ]:
            move()
            page.wait_for_url(SITE + path)
            page.locator(selector).wait_for()
            if selector != READER:
                page.wait_for_function("!document.fullscreenElement")
        self.assertEqual(self.errors, [])

    def test_normal_links_without_api_or_when_disabled(self):
        unavailable = """for (const key of ["requestFullscreen", "webkitRequestFullscreen",
            "webkitRequestFullScreen"]) Element.prototype[key] = undefined;"""
        for auto in (False, True):
            with self.subTest(auto=auto):
                page = self.library(auto=auto, init=unavailable if auto else None)
                page.locator("[data-comic-gallery]").click()
                page.locator("body.book [data-comic-reader]").wait_for()
                self.assertEqual(page.locator("dialog[open]").count(), 0)
                self.assertEqual(self.errors, [])

    def test_modifier_click_preserves_browser_default(self):
        page = self.library()
        # Observe after app handlers and suppress the browser's actual new tab.
        page.evaluate("""() => {
            window.addEventListener("click", event => {
                window.intercepted = event.defaultPrevented;
                event.preventDefault();
            });
        }""")
        page.locator("[data-comic-gallery]").click(modifiers=["ControlOrMeta"])
        self.assertIs(page.evaluate("window.intercepted"), False)
        self.assertEqual(page.url, SITE + "/")
        self.assertEqual(page.locator("dialog[open]").count(), 0)
