"""A forward gesture can leave the reader only after the final canvas is fully scrolled."""
import threading
import unittest

from werkzeug.serving import make_server

try:
    from . import test_reader_rendering as rendering
except ImportError:
    import test_reader_rendering as rendering


@unittest.skipUnless(rendering.sync_playwright, "Requires Playwright")
class ReaderEndTest(unittest.TestCase):
    def test_end_gestures(self):
        app = rendering.fixture(rendering.sample_book(), [])
        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=rendering.QuietHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/"
        with rendering.sync_playwright() as pw:
            for engine, options in ((pw.chromium, {"channel": "chrome"}), (pw.webkit, {})):
                with self.subTest(engine=engine.name), engine.launch(**options) as browser:
                    self.exercise(browser)

    def exercise(self, browser):
        page = browser.new_page(viewport=dict(width=1000, height=700), has_touch=True)
        page.set_default_timeout(6000)
        page.add_init_script("""
            const mode = Number(new URL(location).searchParams.get("mode"));
            localStorage.kthoomSettings = JSON.stringify({
                pageDisplay: mode, direction: mode === 2 ? 1 : 0, autoClose: 1,
                fitMode: 87, prefetch: 0, autoFullscreen: 0, wheelflip: 1
            });
        """)

        def open_last(mode):
            number = 11 if mode == 2 else 12
            page.goto(f"{self.url}?p={number}&mode={mode}")
            page.wait_for_function("kthoomRenderStats.displayed?.includes(11)")
            page.evaluate("() => { window.exits = 0; window.requestReaderExit = () => ++window.exits; }")
            if mode == 1:
                page.wait_for_function("pageSlots[10].width > 1 && currentImage === 11")

        open_last(1)
        self.assertFalse(page.evaluate("readerAtEnd()"))
        page.mouse.move(500, 350)
        page.mouse.wheel(0, 120)
        page.wait_for_function("mainContent.scrollHeight - mainContent.clientHeight - mainContent.scrollTop < 800")
        self.assertFalse(page.evaluate("readerAtEnd()"))
        # A wheel burst can reach the bottom, but it must not also exit.
        page.evaluate("""() => {
            mainContent.dispatchEvent(new WheelEvent('wheel', {deltaY:120, cancelable:true}));
            mainContent.scrollTop = mainContent.scrollHeight;
            mainContent.dispatchEvent(new WheelEvent('wheel', {deltaY:120, cancelable:true}));
            window.lastReaderWheel = performance.now();
        }""")
        self.assertTrue(page.evaluate("readerAtEnd()"))
        self.assertEqual(page.evaluate("window.exits"), 0)
        page.wait_for_function("performance.now() - lastReaderWheel >= 250")
        page.mouse.wheel(0, 120)
        page.wait_for_function("window.exits === 1")

        for mode, key in ((0, "ArrowRight"), (2, "ArrowLeft"), (1, "Space")):
            open_last(mode)
            self.assertFalse(page.evaluate("readerAtEnd()"))
            page.keyboard.down(key)
            page.keyboard.down(key)
            page.keyboard.down(key)
            page.keyboard.up(key)
            self.assertTrue(page.evaluate("readerAtEnd()"))
            self.assertEqual(page.evaluate("window.exits"), 0)
            page.keyboard.press(key)
            self.assertEqual(page.evaluate("window.exits"), 1)
            page.evaluate("settings.autoClose = 0")
            page.keyboard.press(key)
            self.assertEqual(page.evaluate("window.exits"), 1)

        # The last strip canvas is shorter than this portrait viewport.
        page.set_viewport_size(dict(width=400, height=900))
        open_last(1)
        page.wait_for_function("readerAtEnd()")
        page.touchscreen.tap(320, 560)
        page.wait_for_function("window.exits === 1")
