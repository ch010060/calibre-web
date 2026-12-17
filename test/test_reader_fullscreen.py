"""Exercise direct reader gestures and the same-origin gallery host in isolation."""
import threading
import unittest

if __package__:
    from . import test_reader_rendering as rendering
else:
    import test_reader_rendering as rendering


@unittest.skipUnless(rendering.sync_playwright, "Browser probes need Playwright")
class ReaderFullscreenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = rendering.fixture(rendering.sample_book(), [])
        server = rendering.make_server("127.0.0.1", 0, app, threaded=True, request_handler=rendering.QuietHandler)
        cls.addClassCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/"
        pw = rendering.sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 960, "height": 600}, has_touch=True)
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(4000)
        self.page.add_init_script("""
            localStorage.kthoomSettings = JSON.stringify({autoFullscreen: 1, prefetch: 0});
            window.attempts = [];
            let lastEvent = "load";
            for (const type of ["pointerdown", "pointerup", "touchstart", "touchend", "click", "keydown"]) {
                document.addEventListener(type, () => { lastEvent = type; }, true);
            }
            document.addEventListener("DOMContentLoaded", () => {
                window.screenfull = {isEnabled: true, request: async () => {
                    attempts.push(lastEvent);
                    throw new Error("Fullscreen denied");
                }};
            });
        """)

    def test_touch_release_retries_once_and_skips_help(self):
        page = self.page
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        self.assertTrue(page.locator("body.pseudo-fullscreen").count())
        page.evaluate("toggleReaderControls(true)")
        page.locator("#reader-help").tap()
        page.locator("[data-tour-center]").tap()
        page.locator("[data-tour-skip]").tap()
        self.assertEqual(page.evaluate("attempts"), [])
        page.touchscreen.tap(480, 300)
        page.touchscreen.tap(480, 300)
        self.assertEqual(page.evaluate("attempts"), ["pointerup"])
        self.assertEqual(page.locator("#fullscreen").get_attribute("aria-pressed"), "true")
        self.assertEqual(page.evaluate("currentImage"), 0)

    def test_explicit_exit_cancels_deferred_request(self):
        page = self.page
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.evaluate("toggleReaderControls(true)")
        page.locator("#fullscreen").tap()
        page.touchscreen.tap(480, 300)
        self.assertEqual(page.evaluate("attempts"), [])
        self.assertEqual(page.locator("#fullscreen").get_attribute("aria-pressed"), "false")

    def test_managed_reader_delegates_fullscreen_and_back(self):
        page = self.page
        page.route(self.url + "gallery", lambda route: route.fulfill(content_type="text/html", body="""
            <script>
                let active = true;
                window.CalibreImmersive = {
                    owns: child => child === frames[0],
                    active: () => active,
                    toggle() {
                        active = !active;
                        frames[0].dispatchEvent(new Event("calibre-immersive-change"));
                    },
                    back() { document.title = "Back"; }
                };
            </script>
            <iframe src="/" width="900" height="540"></iframe>
        """))
        page.goto(self.url + "gallery")
        frame = page.frames[1]
        frame.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        for expected in ("true", "false", "true"):
            self.assertEqual(frame.locator("#fullscreen").get_attribute("aria-pressed"), expected)
            self.assertEqual(frame.evaluate("attempts"), [])
            frame.evaluate("document.querySelector('#fullscreen').click()")
        frame.evaluate("document.querySelector('#closeTab').click()")
        self.assertEqual(page.title(), "Back")
