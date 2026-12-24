"""A real comic reader with bookmarks routed to isolated Flask + SQLite."""
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from types import SimpleNamespace

from flask import before_render_template
from werkzeug.serving import make_server

try:
    from . import test_home_history as history, test_reader_rendering as rendering
except ImportError:
    import test_home_history as history
    import test_reader_rendering as rendering


@unittest.skipUnless(rendering.sync_playwright, "Requires Playwright")
class ResumeTest(unittest.TestCase):
    def test_resume(self):
        with rendering.sync_playwright() as pw:
            for engine, options in ((pw.chromium, {"channel": "chrome"}), (pw.webkit, {})):
                with self.subTest(engine=engine.name), engine.launch(**options) as browser:
                    self.exercise(browser)

    def exercise(self, browser):
        db = history.HomeHistoryTest()
        db.setUp()
        self.addCleanup(db.doCleanups)
        for mock in (patch.object(history.web, "_comic_archive_path", return_value="fixture"),
                     patch.object(history.web, "archive_version", return_value="v1"),
                     patch.object(history.helper, "config", SimpleNamespace(config_read_column=0))):
            mock.start()
            self.addCleanup(mock.stop)
        app = rendering.fixture(rendering.sample_book(), [])
        state = dict(page=1, base="0:0")
        offline = False

        @before_render_template.connect_via(app)
        def signed_in(sender, template, context, **extra):
            context["g"]["user"].update(id=1, is_authenticated=True, is_anonymous=False)
            context.update(reader_visit=history.home_history.new_visit(), comic_revision="v1",
                           comic_base=state["base"], bookmark=dict(bookmark_key=str(state["page"] - 1)),
                           reader_preferences=dict(url="/prefs", account=1, settings={"direction": 1}))

        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=rendering.QuietHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(before_render_template.disconnect, signed_in, app)
        url = f"http://127.0.0.1:{server.server_port}/"

        def bookmark(route):
            if offline:
                return route.abort()
            req = route.request
            result = db.client.open("/1/CBZ", method=req.method, query_string=urlsplit(req.url).query,
                                    headers={"X-Test-User": "1"}, data=req.post_data,
                                    content_type="application/x-www-form-urlencoded")
            state.update(history.web._comic_position(1, 1, "cbz"))
            route.fulfill(status=result.status_code, body=result.data, content_type=result.content_type)

        def open_reader(index):
            page = browser.new_page(viewport=dict(width=390, height=844), has_touch=True)
            page.set_default_timeout(6000)
            page.route("**/web.set_bookmark*", bookmark)
            page.route("**/prefs", lambda r: r.fulfill(json=dict(account=1, settings={"direction": 1})))
            with page.expect_response("**/web.set_bookmark"):
                page.goto(url + "?p=" + str(index))
            self.assertEqual(state["page"], index)
            self.assertEqual(page.url, url)
            return page

        a = open_reader(3)
        for _ in range(5):
            with a.expect_response("**/web.set_bookmark"):
                a.keyboard.press("ArrowLeft")
        self.assertEqual(state["page"], 8)
        with a.expect_response("**/web.set_bookmark"):
            a.reload()
        self.assertEqual(a.evaluate("savedPage+1"), 8)
        self.assertEqual(state["page"], 8)
        offline = True
        a.keyboard.press("ArrowLeft")
        a.locator("#progress-retry").wait_for()
        offline = False
        with a.expect_response("**/web.set_bookmark"):
            a.reload()
        self.assertEqual(state["page"], 9)
        b = open_reader(10)
        a.bring_to_front()
        a.keyboard.press("ArrowLeft")
        a.keyboard.press("ArrowLeft")
        a.locator("#progress-keep").wait_for()
        self.assertEqual(state["page"], 10)
        with a.expect_response("**/web.set_bookmark"):
            a.locator("#progress-keep").click()
        self.assertEqual(state["page"], 11)
        b.bring_to_front()
        b.evaluate("window.dispatchEvent(new Event('online'))")
        b.locator("#progress-remote").wait_for()
        with b.expect_response("**/web.set_bookmark"):
            b.locator("#progress-remote").click()
        self.assertEqual(b.evaluate("savedPage+1"), 11)
        self.assertEqual(state["page"], 11)

        # The departing tab's final save lands after the reload template read its base.
        b.wait_for_load_state("networkidle")
        version = state["base"]
        state["base"] = "0:0"
        reload_page = browser.new_page()
        reload_page.set_default_timeout(6000)
        reload_page.route("**/web.set_bookmark*", bookmark)
        reload_page.add_init_script("""{
            const [visit, sequence] = "%s".split(":").map(Number);
            sessionStorage.setItem("comic-draft:1:1:cbz:v1", JSON.stringify({
                visit, sequence, base: "0:0", bookmark: 10, total: 12, time: Date.now()
            }));
        }""" % version)
        with reload_page.expect_response("**/web.set_bookmark") as first:
            reload_page.goto(url)
        self.assertEqual(first.value.status, 409)
        reload_page.wait_for_load_state("networkidle")
        self.assertTrue(reload_page.locator("#progress-sync").is_hidden())
        self.assertNotEqual(state["base"], version)
        self.assertEqual(state["page"], 11)
