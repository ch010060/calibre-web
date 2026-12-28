"""Reader input regressions on a local, generated archive in Chrome and WebKit."""
import json
import threading
import unittest

from werkzeug.serving import make_server

if __package__:
    from .test_reader_rendering import QuietHandler, fixture, sample_book, sync_playwright
else:
    from test_reader_rendering import QuietHandler, fixture, sample_book, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ReaderInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = make_server("127.0.0.1", 0, fixture(sample_book(), []), threaded=True, request_handler=QuietHandler)
        cls.addClassCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/"
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browsers = []
        for engine, options in ((pw.chromium, {"channel": "chrome"}), (pw.webkit, {})):
            browser = engine.launch(**options)
            cls.addClassCleanup(browser.close)
            cls.browsers.append(browser)

    def open_reader(self, browser, number=1, **options):
        page = browser.new_page(viewport={"width": 1000, "height": 700})
        self.addCleanup(page.close)
        errors = []
        self.addCleanup(self.assertFalse, errors)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(6000)
        config = dict(prefetch=0, autoFullscreen=0, autoClose=1, **options)
        page.add_init_script(f"localStorage.kthoomSettings = JSON.stringify({json.dumps(config)})")
        page.goto(f"{self.url}?p={number}")
        self.wait_page(page, number)
        page.evaluate("""() => {
            window.exits = 0;
            window.requestReaderExit = () => ++window.exits;
            window.wheel = (deltaY, options = {}, target = mainContent) => target.dispatchEvent(
                new WheelEvent("wheel", {deltaY, bubbles: true, cancelable: true, ...options}));
        }""")
        return page

    def wait_page(self, page, number):
        page.wait_for_function("i => window.__kthoomRenderStats?.committedPage === i", arg=number - 1)

    def test_space_scrolls_before_turning_and_holding_stops_at_the_edge(self):
        for browser in self.browsers:
            with self.subTest(engine=browser.browser_type.name):
                page = self.open_reader(browser, number=2, fitMode=87)
                page.keyboard.down("Space")
                self.assertTrue(page.evaluate("currentImage === 1 && mainContent.scrollTop > 0 && !atScrollEnd(mainContent)"))
                for _ in range(3):
                    page.keyboard.down("Space")
                page.keyboard.up("Space")
                self.assertTrue(page.evaluate("currentImage === 1 && atScrollEnd(mainContent)"))
                page.keyboard.press("Shift+Space")
                self.assertTrue(page.evaluate("currentImage === 1 && !atScrollEnd(mainContent)"))
                page.keyboard.press("Shift+Space")
                self.assertEqual(page.evaluate("mainContent.scrollTop"), 0)
                page.keyboard.press("Shift+Space")
                self.wait_page(page, 1)
                page.evaluate("mainContent.scrollTop = mainContent.scrollHeight")
                page.keyboard.press("Space")
                self.wait_page(page, 2)

    def test_modified_cancelled_and_composing_keys_are_not_reader_commands(self):
        for browser in self.browsers:
            with self.subTest(engine=browser.browser_type.name):
                page = self.open_reader(browser, number=2)
                self.assertTrue(page.evaluate("""() => {
                    for (const data of [{altKey:true}, {metaKey:true}, {ctrlKey:true}, {isComposing:true}]) {
                        for (const [key, keyCode] of [["ArrowLeft",37], [" ",32], ["r",82]]) {
                            const event = new KeyboardEvent("keydown", {key, keyCode, ...data, bubbles:true, cancelable:true});
                            if (!mainContent.dispatchEvent(event)) return false;
                        }
                    }
                    return currentImage === 1 && settings.rotateTimes === 0;
                }"""))
                page.evaluate("mainContent.addEventListener('keydown', e => e.preventDefault(), {once:true})")
                page.keyboard.press("ArrowRight")
                self.assertEqual(page.evaluate("currentImage"), 1)
                page.mouse.move(200, 4)
                page.locator("#setting").click()
                page.keyboard.press("Escape")
                page.locator("#settings-modal").wait_for(state="hidden")
                page.keyboard.press("ArrowRight")
                self.wait_page(page, 3)

    def test_strip_default_scrolls_natively_even_at_end(self):
        for browser in self.browsers:
            with self.subTest(engine=browser.browser_type.name):
                page = self.open_reader(browser, pageDisplay=1, fitMode=87)
                page.mouse.move(500, 350)
                page.mouse.wheel(0, 120)
                page.wait_for_function("mainContent.scrollTop > 0")
                self.assertTrue(page.evaluate("currentImage === 0 && mainContent.scrollTop < mainContent.clientHeight"))
                page = self.open_reader(browser, number=12, pageDisplay=1, fitMode=87)
                page.evaluate("mainContent.scrollTop = mainContent.scrollHeight")
                page.wait_for_function("readerAtEnd()")
                self.assertTrue(page.evaluate("wheel(120) && exits === 0"))
                page.keyboard.press("Space")
                self.assertEqual(page.evaluate("exits"), 1)

    def test_enabled_wheel_threshold_momentum_direction_and_scope(self):
        for browser in self.browsers:
            for strip in (0, 1):
                with self.subTest(engine=browser.browser_type.name, strip=strip):
                    page = self.open_reader(browser, number=2, pageDisplay=strip, direction=1, wheelflip=1)
                    self.assertTrue(page.evaluate("""() => {
                        // Observe the reader's decision, then suppress native browser
                        // actions such as zoom and horizontal scrolling in this probe.
                        const decisions = [];
                        const observe = event => {
                            decisions.push(event.defaultPrevented);
                            event.preventDefault();
                        };
                        window.addEventListener("wheel", observe, {passive:false});
                        for (const options of [{ctrlKey:true}, {metaKey:true}, {shiftKey:true}, {altKey:true}, {deltaX:140}]) {
                            wheel(100, options);
                        }
                        wheel(120, {}, document.getElementById('tocView'));
                        window.removeEventListener("wheel", observe);
                        if (decisions.length !== 6 || decisions.some(Boolean)) return false;
                        wheel(3);
                        wheel(5);
                        return currentImage === 1;
                    }"""))
                    page.evaluate("""() => {
                        wheel(18);
                        wheel(23);
                        for (const dy of [120, 95, 70, 40, 20, 8, -5]) wheel(dy);
                    }""")
                    self.wait_page(page, 3 if strip else 1)
                    page.evaluate("wheel(-120)")
                    self.wait_page(page, 2)
                    self.assertEqual(page.evaluate("exits"), 0)

    def test_desktop_arrow_overlays_forward_wheel_gestures(self):
        page = self.open_reader(self.browsers[0], direction=0, arrow=1, wheelflip=1)
        for side, delta, target in [("right", 120, 2), ("left", -120, 1)]:
            page.locator("#" + side).hover()
            page.mouse.wheel(0, delta)
            self.wait_page(page, target)

    def test_discrete_ticks_do_not_share_a_page_lock(self):
        for browser in self.browsers:
            with self.subTest(engine=browser.browser_type.name):
                page = self.open_reader(browser, wheelflip=1)
                self.assertEqual(page.evaluate("""() => {
                    const positions = [];
                    for (const deltaMode of [WheelEvent.DOM_DELTA_LINE, WheelEvent.DOM_DELTA_PAGE]) {
                        wheel(1, {deltaMode});
                        positions.push(currentImage);
                    }
                    return positions;
                }"""), [1, 2])
                self.wait_page(page, 3)

    def test_settings_sync_binds_only_one_listener_and_restores_native_scroll(self):
        for browser in self.browsers:
            with self.subTest(engine=browser.browser_type.name):
                page = self.open_reader(browser, pageDisplay=1)
                self.assertEqual(page.evaluate("""() => {
                    const changes = [];
                    for (const name of ['addEventListener', 'removeEventListener']) {
                        const original = mainContent[name];
                        mainContent[name] = function(type, ...args) {
                            if (type === 'wheel') changes.push(name);
                            return original.call(this, type, ...args);
                        };
                    }
                    document.getElementById("yWheelFlip").click();
                    kthoom.setSettings();
                    kthoom.setSettings();
                    document.getElementById("nWheelFlip").click();
                    kthoom.setSettings();
                    return changes;
                }"""), ["addEventListener", "removeEventListener"])
                page.mouse.move(500, 350)
                page.mouse.wheel(0, 120)
                page.wait_for_function("mainContent.scrollTop > 0")
                self.assertEqual(page.evaluate("currentImage"), 0)
