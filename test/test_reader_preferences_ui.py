"""Account-backed comic reader checks with separate desktop and touch browsers."""
import threading
import unittest

from flask import before_render_template, request
from werkzeug.serving import make_server

if __package__:
    from .test_reader_rendering import QuietHandler, fixture, sample_book, sync_playwright
else:
    from test_reader_rendering import QuietHandler, fixture, sample_book, sync_playwright


API = "/ajax/reader-preferences"


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ReaderPreferencesUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = sample_book()
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.settings = {}
        self.writes = []
        self.errors = []
        self.unavailable = False
        app = fixture(self.book, [])

        @before_render_template.connect_via(app)
        def signed_in(sender, template, context, **extra):
            context["g"]["user"].update(id=1, is_authenticated=True, is_anonymous=False)
            context["csrf_token"] = lambda: "fixture"
            context["reader_visit"] = 123
            context["reader_preferences"] = dict(url=API, account=1, settings=self.settings)

        self.addCleanup(before_render_template.disconnect, signed_in, app)

        @app.route("/web.personal_shelves_api")
        def shelves():
            return dict(favorite=[], later=[])

        @app.route(API, methods=["POST"])
        def preferences():
            data = request.get_json()
            if data.get("account") != 1 or request.headers.get("X-CSRFToken") != "fixture":
                return "", 403
            if data["action"] == "save":
                self.writes.append(data["settings"])
                if self.unavailable:
                    return "", 503
                self.settings.update(data["settings"])
            elif data["action"] != "get":
                return "", 400
            return dict(account=1, settings=self.settings)

        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/"

    def open_reader(self, touch=False):
        viewport = dict(width=834, height=1194) if touch else dict(width=1440, height=940)
        page = self.browser.new_page(viewport=viewport, has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(6000)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.add_init_script("""localStorage.kthoomSettings = JSON.stringify({
            direction: 1, cacheMiB: 128, pageDisplay: 1
        })""")
        page.goto(self.url)
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        if not touch:
            page.mouse.move(200, 4)
        return page

    def tearDown(self):
        self.assertFalse(self.errors)

    def test_desktop_changes_reach_tablet_without_reading_or_updating_legacy_storage(self):
        desktop = self.open_reader()
        self.assertTrue(desktop.locator("#leftToRight").is_checked())
        self.assertTrue(desktop.locator("#singlePage").is_checked())
        desktop.keyboard.press("ArrowRight")
        desktop.wait_for_function("kthoomRenderStats.committedPage === 1")
        desktop.wait_for_load_state("networkidle")
        self.assertEqual(self.writes, [])

        with desktop.expect_response(self.url.rstrip("/") + API) as saved:
            desktop.locator('#reader-toolbar [data-mode="2"]').click()
        self.assertTrue(saved.value.ok)
        desktop.locator("#setting").click()
        with desktop.expect_response(self.url.rstrip("/") + API) as saved:
            desktop.locator("#cacheMiB").select_option("256")
        self.assertTrue(saved.value.ok)
        self.assertEqual(self.writes, [{"pageDisplay": 2}, {"cacheMiB": 256}])
        self.assertEqual(desktop.evaluate("JSON.parse(localStorage.kthoomSettings)"),
                         {"direction": 1, "cacheMiB": 128, "pageDisplay": 1})

        tablet = self.open_reader(touch=True)
        tablet.locator("#mainContent.two-pages").wait_for()
        self.assertTrue(tablet.locator("#leftToRight").is_checked())
        self.assertEqual(tablet.locator("#cacheMiB").input_value(), "256")
        self.assertEqual(len(self.writes), 2)

    def test_return_to_open_reader_refreshes_without_resetting_position_or_writing_back(self):
        self.settings.update(prefetch=0)
        tablet = self.open_reader(touch=True)
        tablet.keyboard.press("ArrowRight")
        tablet.wait_for_function("kthoomRenderStats.committedPage === 1")
        self.settings.update(direction=1, theme="dark")
        tablet.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        tablet.locator("#reader-timeline[dir=rtl]").wait_for()
        self.assertEqual(tablet.locator("body.dark-theme").count(), 1)
        self.assertTrue(tablet.locator("#rightToLeft").is_checked())
        tablet.wait_for_load_state("networkidle")
        self.assertEqual(tablet.evaluate("[currentImage, savedPage]"), [1, 1])
        self.assertEqual(self.writes, [])

    def test_refresh_keeps_scroll_offset_in_single_and_strip_modes(self):
        for mode in (0, 1):
            with self.subTest(mode=mode):
                self.settings.update(pageDisplay=mode, fitMode=87, prefetch=0)
                page = self.open_reader()
                page.locator("#mainContent").evaluate("el => el.scrollTop = 240")
                page.wait_for_function("document.getElementById('mainContent').scrollTop === 240")
                commits = page.evaluate("kthoomRenderStats.commits")
                self.settings.update(prefetch=3)
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                page.wait_for_function("n => kthoomRenderStats.commits > n", arg=commits)
                self.assertEqual(page.locator("#mainContent").evaluate("el => el.scrollTop"), 240)
                self.assertEqual(self.writes, [])
                page.close()

    def test_pagehide_supersedes_active_save_with_all_unsaved_fields(self):
        page = self.open_reader()
        held = []

        def hold_first(route):
            if route.request.post_data_json["action"] == "save" and not held:
                held.append(route)
            else:
                route.continue_()

        page.route("**" + API, hold_first)
        with page.expect_request(lambda r: r.url.endswith(API) and r.post_data_json["action"] == "save"):
            page.evaluate("settings.theme = 'dark'; settings.direction = 1; updatePage()")
        with page.expect_response(lambda r: r.url.endswith(API) and r.request.post_data_json["action"] == "save") as saved:
            page.evaluate("""document.getElementById('lightTheme').click();
                             window.dispatchEvent(new Event('pagehide'))""")
        last = saved.value.request.post_data_json
        first = held[0].request.post_data_json
        self.assertEqual(last["settings"], {"direction": 1, "theme": "light"})
        self.assertEqual(last["visit"], 123)
        self.assertEqual(last["visit"], first["visit"])
        self.assertGreater(last["sequence"], first["sequence"])
        held[0].fulfill(json={"account": 1, "settings": first["settings"]})
        page.wait_for_load_state("networkidle")
        self.assertTrue(page.locator("#lightTheme").is_checked())
        self.assertTrue(page.locator("#rightToLeft").is_checked())

    def test_rapid_edits_while_first_save_is_in_flight_keep_latest_values(self):
        page = self.open_reader()
        page.locator("#setting").click()
        held = []

        def hold_first_save(route):
            if route.request.post_data_json["action"] == "save" and not held:
                held.append(route)
            else:
                route.continue_()

        page.route("**" + API, hold_first_save)
        with page.expect_request(lambda r: r.url.endswith(API) and r.post_data_json["action"] == "save"):
            page.locator("#darkTheme").check()
        page.locator("#cacheMiB").select_option("128")
        page.locator("#cacheMiB").select_option("512")
        page.locator("#lightTheme").check()
        self.assertEqual(self.writes, [])
        with page.expect_response(lambda r: r.url.endswith(API) and
                                  r.request.post_data_json.get("settings", {}).get("cacheMiB") == 512) as saved:
            held[0].continue_()
        self.assertTrue(saved.value.ok)
        self.assertEqual(self.writes, [{"theme": "dark"}, {"cacheMiB": 512, "theme": "light"}])
        self.assertEqual(page.locator("#cacheMiB").input_value(), "512")
        self.assertTrue(page.locator("#lightTheme").is_checked())

    def test_retry_sends_only_changed_settings_after_failed_save(self):
        self.settings.update(prefetch=0)
        page = self.open_reader()
        self.unavailable = True
        page.locator("#setting").click()
        page.locator("#darkTheme").check()
        retry = page.locator("#reader-settings-retry")
        retry.wait_for()
        self.assertNotIn("theme", self.settings)
        self.settings.update(prefetch=2)
        self.unavailable = False
        with page.expect_response(self.url.rstrip("/") + API) as saved:
            retry.click()
        self.assertTrue(saved.value.ok)
        retry.wait_for(state="hidden")
        self.assertEqual(self.settings, {"prefetch": 2, "theme": "dark"})
        self.assertEqual(self.writes, [{"theme": "dark"}, {"theme": "dark"}])
