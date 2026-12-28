"""Check gestures against real committed canvases, on the generated reader archive."""
import threading
import unittest

from werkzeug.serving import make_server

if __package__:
    from .test_reader_rendering import QuietHandler, fixture, sample_book, sync_playwright
else:
    from test_reader_rendering import QuietHandler, fixture, sample_book, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ReaderLensTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = make_server("127.0.0.1", 0, fixture(sample_book(), []), threaded=True, request_handler=QuietHandler)
        cls.addClassCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/"
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browsers = [pw.chromium.launch(channel="chrome"), pw.webkit.launch()]
        for browser in cls.browsers:
            cls.addClassCleanup(browser.close)

    def reader(self, browser, strip=False):
        page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        self.addCleanup(page.close)
        errors = []
        self.addCleanup(self.assertFalse, errors)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(5000)
        page.add_init_script("localStorage.kthoomSettings = JSON.stringify({direction:0, autoFullscreen:0,"
                             "wheelflip:1, prefetch:0, fitMode:87, pageDisplay:%d})" % strip)
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        return page

    def test_hold_release_and_explicit_zoom_do_not_flip_or_request_a_page(self):
        for browser in self.browsers:
            with self.subTest(engine=browser.browser_type.name):
                page = self.reader(browser)
                page.wait_for_load_state("networkidle")
                before = page.evaluate("kthoomRenderStats.commits")
                reads = []
                page.on("request", lambda req: reads.append(req.url) if "web.serve_book" in req.url else None)
                page.mouse.move(300, 365)
                page.mouse.down()
                page.locator("#reader-lens").wait_for()
                color = page.locator("#reader-lens canvas").evaluate("""c =>
                    [...c.getContext('2d').getImageData(c.width/2, c.height/2, 1, 1).data]""")
                self.assertEqual(color, [151, 81, 64, 255])
                page.mouse.up()
                page.locator("#reader-lens").wait_for(state="hidden")
                self.assertEqual(page.locator("#reader-lens canvas").evaluate("c => c.width"), 0)
                page.touchscreen.tap(195, 360)
                page.locator("#reader-zoom").click()
                page.locator("#reader-lens-tools [data-action=in]").click()
                self.assertEqual(page.locator("#reader-lens span").text_content(), "250%")
                page.keyboard.press("ArrowRight")
                page.evaluate("mainContent.dispatchEvent(new WheelEvent('wheel',{deltaY:100}))")
                page.keyboard.press("Escape")
                self.assertFalse(page.evaluate("readerLens.active()"))
                self.assertEqual(page.evaluate("[currentImage, kthoomRenderStats.commits]"), [0, before])
                self.assertEqual(reads, [])

    def test_touch_hold_drag_release_and_cancel_keep_strip_still(self):
        page = self.reader(self.browsers[0], strip=True)
        cdp = page.context.new_cdp_session(page)

        def touch(kind, *points):
            cdp.send("Input.dispatchTouchEvent", {"type": "touch" + kind, "touchPoints": [
                {"id": n, "x": x, "y": y} for n, (x, y) in enumerate(points)]})

        for end in ("End", "Cancel"):
            touch("Start", (313, 426))
            page.locator("#reader-lens").wait_for()
            for i in range(11):
                touch("Move", (313 - i * 22, 426 - i * 12))
            self.assertTrue(page.evaluate("readerLens.active()"))
            touch(end)
            page.locator("#reader-lens").wait_for(state="hidden")
            self.assertEqual(page.evaluate("[currentImage, mainContent.scrollTop]"), [0, 0])
        touch("Start", (220, 406))
        touch("Start", (220, 406), (140, 378))
        page.wait_for_timeout(460)
        self.assertFalse(page.evaluate("readerLens.active()"))
        touch("End")
        self.assertEqual(page.evaluate("currentImage"), 0)
        touch("Start", (220, 406))
        for i in range(1, 7):
            touch("Move", (220, 406 - i * 20))
        touch("End")
        page.wait_for_function("mainContent.scrollTop > 0")
        self.assertFalse(page.evaluate("readerLens.active()"))

    def test_pen_hold_and_native_pinch_do_not_advance(self):
        page = self.reader(self.browsers[0], strip=True)
        cdp = page.context.new_cdp_session(page)
        pen = {"x": 292, "y": 414, "button": "left", "pointerType": "pen", "clickCount": 1}
        cdp.send("Input.dispatchMouseEvent", dict(pen, type="mousePressed", buttons=1))
        page.locator("#reader-lens").wait_for()
        cdp.send("Input.dispatchMouseEvent", dict(pen, type="mouseReleased", buttons=0))
        page.locator("#reader-lens").wait_for(state="hidden")
        self.assertEqual(page.evaluate("currentImage"), 0)
        for i in range(10):
            cdp.send("Input.dispatchTouchEvent", {
                "type": "touchMove" if i else "touchStart",
                "touchPoints": [{"x": 215 + i * 14, "y": 366}, {"x": 165 - i * 14, "y": 366}]
            })
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_function("visualViewport.scale > 1")
        self.assertEqual(page.evaluate("[readerLens.active(),currentImage]"), [False, 0])

    def test_profiles_and_disabled_hold(self):
        page = self.reader(self.browsers[0])
        page.evaluate("readerDevice.update({lens:false})")
        page.mouse.move(305, 415)
        page.mouse.down()
        page.wait_for_timeout(460)
        self.assertFalse(page.evaluate("readerLens.active()"))
        page.mouse.up()
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.touchscreen.tap(241, 355)
        self.assertEqual(page.evaluate("currentImage"), 0)
        page.evaluate("readerDevice.update({profile:'turn'})")
        page.touchscreen.tap(241, 355)
        page.wait_for_function("kthoomRenderStats.committedPage === 1")
        page.evaluate("readerDevice.update({profile:'onehand'})")
        page.touchscreen.tap(241, 355)
        self.assertEqual(page.evaluate("currentImage"), 1)
        page.touchscreen.tap(241, 664)
        page.wait_for_function("kthoomRenderStats.committedPage === 2")
