"""Home Screen help stays separate from onboarding and reader gestures."""
import threading
import unittest

from werkzeug.serving import make_server

if __package__:
    from . import test_personal_home as home, test_reader_rendering as reader
    from .test_library_controls import SITE, serve_library
else:
    import test_personal_home as home
    import test_reader_rendering as reader
    from test_library_controls import SITE, serve_library


@unittest.skipUnless(reader.sync_playwright, "Requires Playwright")
class AppTest(unittest.TestCase):
    def test_install_only_in_https_ios_browser(self):
        db = home.HomeTest()
        db.setUp()
        self.addCleanup(db.doCleanups)
        html = db.client.get("/").get_data(as_text=True)
        with reader.sync_playwright() as pw, pw.webkit.launch() as browser:
            for agent, mode, secure, expected in (
                ("iPhone", "browser", True, True), ("Macintosh", "browser", True, True),
                ("iPhone", "legacy", True, False), ("iPad", "standalone", True, False),
                ("iPhone", "browser", False, False), ("Windows", "browser", True, False)
            ):
                with self.subTest(agent=agent, mode=mode, secure=secure):
                    page = browser.new_page(viewport=dict(width=390, height=844), has_touch=agent != "Windows",
                                            user_agent="Mozilla/5.0 (" + agent + ")")
                    page.set_default_timeout(4000)
                    page.route("**/*", lambda route: serve_library(route, html))
                    if agent == "Macintosh":
                        page.add_init_script("Object.defineProperty(navigator, 'maxTouchPoints', {value: 5})")
                    if mode == "legacy":
                        page.add_init_script("Object.defineProperty(navigator, 'standalone', {value: true})")
                    if mode == "standalone":
                        page.add_init_script("""const media = window.matchMedia.bind(window);
                            window.matchMedia = q => media(q === '(display-mode: standalone)' ? 'all' : q)""")
                    page.goto(SITE.replace("http:", "https:") if secure else SITE)
                    page.locator("#home-tour-help").click()
                    guide = page.locator(".ot-install")
                    self.assertEqual(guide.is_visible(), expected)
                    self.assertEqual(page.locator("html[data-standalone]").count(), int(mode != "browser"))
                    if expected:
                        guide.locator("summary").click()
                        self.assertIn("Safari", guide.inner_text())
                        page.set_viewport_size(dict(width=844, height=390))
                        page.locator("[data-tour-next]").click()
                        self.assertFalse(guide.is_visible())
                    page.close()

    def test_cancel_and_hold_do_not_turn(self):
        app = reader.fixture(reader.sample_book(), [])
        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=reader.QuietHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with reader.sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
            page = browser.new_page(viewport=dict(width=390, height=844), is_mobile=True, has_touch=True)
            page.set_default_timeout(5000)
            page.add_init_script("localStorage.kthoomSettings = JSON.stringify({direction:0, autoFullscreen:0})")
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
            cdp = page.context.new_cdp_session(page)
            for end in ("touchCancel", "touchEnd"):
                cdp.send("Input.dispatchTouchEvent", dict(type="touchStart", touchPoints=[dict(x=310, y=400)]))
                if end == "touchEnd":
                    page.wait_for_timeout(560)
                cdp.send("Input.dispatchTouchEvent", dict(type=end, touchPoints=[]))
                self.assertEqual(page.evaluate("currentImage"), 0)
            page.touchscreen.tap(310, 400)
            page.wait_for_function("savedPage === 1")
            self.assertEqual(page.locator("#titlebar.controls-visible").count(), 0)
