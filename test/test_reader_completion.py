"""Exercise the real canvas observer and checked bookmark route with synthetic pages."""
import io
import json
import threading
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from flask import before_render_template
from werkzeug.serving import make_server

try:
    from . import test_home_history as history, test_reader_rendering as rendering
except ImportError:
    import test_home_history as history
    import test_reader_rendering as rendering


@unittest.skipUnless(rendering.sync_playwright, "Requires Playwright")
class ReaderCompletionTest(unittest.TestCase):
    def setUp(self):
        book = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(rendering.sample_book())) as src, \
                zipfile.ZipFile(book, "w", zipfile.ZIP_DEFLATED) as dest:
            for name in ("00.png", "01.png", "02.png", "03.png", "04.png"):
                dest.writestr(name, src.read(name))
        self.app = rendering.fixture(book.getvalue(), [])
        server = make_server("127.0.0.1", 0, self.app, threaded=True, request_handler=rendering.QuietHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/"

    def test_completion_and_exit(self):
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
        history.ub.set_personal_membership(1, 1, "later", True)
        db.session.commit()
        state = dict(base="0:0")
        prefs = dict(direction=0, autoClose=1, fitMode=66, prefetch=4, pageDisplay=0)

        @before_render_template.connect_via(self.app)
        def signed_in(sender, template, context, **extra):
            context["g"]["user"].update(id=1, is_authenticated=True, is_anonymous=False)
            context.update(reader_visit=history.home_history.new_visit(), comic_revision="v1",
                           comic_base=state["base"], reader_preferences=dict(url="/prefs", account=1, settings=prefs))

        self.addCleanup(before_render_template.disconnect, signed_in, self.app)
        failure = None
        held = []
        packets = []

        def bookmark(route):
            req = route.request
            if req.method == "POST":
                data = parse_qs(req.post_data)
                packets.append((int(data["bookmark"][0]) + 1, json.loads(data["seen"][0]), data["finished"][0]))
                if failure == "slow":
                    held.append(route)
                    return
                if failure:
                    route.fulfill(status=failure, json=dict(page=2, base="1:2", visit=history.home_history.new_visit()))
                    return
            result = db.client.open("/1/CBZ", method=req.method, query_string=urlsplit(req.url).query,
                                    headers={"X-Test-User": "1"}, data=req.post_data,
                                    content_type="application/x-www-form-urlencoded")
            state.update(history.web._comic_position(1, 1, "cbz"))
            route.fulfill(status=result.status_code, body=result.data, content_type=result.content_type)

        def open_page(number):
            page = browser.new_page(viewport=dict(width=1000, height=700))
            page.set_default_timeout(7000)
            page.route("**/web.set_bookmark*", bookmark)
            page.route("**/prefs", lambda r: r.fulfill(json=dict(account=1, settings=prefs)))
            page.goto(self.url + "?p=" + str(number))
            page.wait_for_function("n => savedPage === n - 1", arg=number)
            page.evaluate("() => { window.exits = 0; window.closeReaderWindow = () => ++window.exits; }")
            return page

        # Statistics are disabled. A direct jump to the back cover must not count warm pages.
        p = open_page(5)
        p.wait_for_timeout(780)
        self.assertEqual(packets[-1], (5, [5], "1"))
        self.assertFalse(db.rows()[0]["finished"])
        self.assertIsNotNone(db.session.query(history.ub.PersonalShelf).one().later_at)
        p.close()

        # A new visit contributes two more pages. Skipping page 3 is not coverage.
        p = open_page(1)
        for index in (2, 4):
            p.wait_for_timeout(700)
            with p.expect_response("**/web.set_bookmark"):
                p.evaluate("n => { currentImage = n - 1; pageDisplayUpdate(); }", index)
        self.assertEqual(packets[-1][1], [2])
        self.assertFalse(db.rows()[0]["finished"])
        p.wait_for_timeout(700)
        with p.expect_response("**/web.set_bookmark"):
            p.keyboard.press("ArrowRight")
        p.wait_for_timeout(750)
        self.assertTrue(db.rows()[0]["finished"])
        self.assertEqual(db.session.query(history.ub.PersonalShelf).count(), 0)
        p.keyboard.press("ArrowRight")
        p.wait_for_function("window.exits === 1")
        p.close()

        for failure, selector in ((409, "#progress-keep"), (503, "#progress-retry")):
            p = open_page(5)
            p.locator(selector).wait_for()
            p.keyboard.press("ArrowRight")
            self.assertEqual(p.evaluate("window.exits"), 0)
            self.assertTrue(p.evaluate("Object.keys(sessionStorage).some(k => k.startsWith('comic-draft:'))"))
            p.keyboard.press("Escape")
            self.assertEqual(p.evaluate("window.exits"), 1)
            p.close()

        failure = "slow"
        p = open_page(5)
        p.wait_for_timeout(700)
        p.keyboard.press("ArrowRight")
        self.assertEqual(p.evaluate("window.exits"), 0)
        self.assertEqual(len(held), 1)
        failure = None
        bookmark(held.pop())
        p.wait_for_function("window.exits === 1")
        p.close()

        # A stalled save must leave retry available, with no surprise exit on recovery.
        failure = "slow"
        p = open_page(5)
        p.wait_for_timeout(700)
        p.keyboard.press("ArrowRight")
        p.locator("#progress-retry").wait_for()
        self.assertEqual(p.evaluate("window.exits"), 0)
        failure = None
        with p.expect_response("**/web.set_bookmark") as retried:
            p.locator("#progress-retry").click()
        self.assertEqual(retried.value.status, 201)
        p.locator("#progress-sync").wait_for(state="hidden")
        # WebKit can still target the retry button until the next layout.
        p.wait_for_function("readerAtEnd() && !document.activeElement.closest('#progress-sync')")
        self.assertEqual(p.evaluate("window.exits"), 0)
        p.keyboard.press("ArrowRight")
        p.wait_for_function("window.exits === 1")
        p.close()

    def test_strip_scroll_commits_an_already_visible_last_page(self):
        prefs = dict(account=1, settings=dict(direction=0, fitMode=87, prefetch=4, pageDisplay=1))

        @before_render_template.connect_via(self.app)
        def signed_in(sender, template, context, **extra):
            context["g"]["user"].update(id=1, is_authenticated=True, is_anonymous=False)
            context.update(reader_visit=history.home_history.new_visit(), comic_revision="v1", comic_base="0:0",
                           reader_preferences=dict(url="/prefs", **prefs), activity_url="/activity")

        self.addCleanup(before_render_template.disconnect, signed_in, self.app)
        with rendering.sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
            p = browser.new_page(viewport=dict(width=400, height=900), has_touch=True)
            p.set_default_timeout(7000)
            p.route("**/prefs", lambda r: r.fulfill(json=prefs))
            p.route("**/web.set_bookmark*", lambda r: r.fulfill(status=201))
            p.route("**/activity", lambda r: r.fulfill(status=201))
            p.goto(self.url + "?p=4")
            p.wait_for_function("pageSlots[4]?.width > 1 && savedPage === 3")
            # Let the final canvas pass its dwell gate before committing it as the current page.
            p.evaluate("mainContent.scrollTop = mainContent.scrollHeight - mainContent.clientHeight - 100")
            p.wait_for_timeout(800)
            self.assertFalse(p.evaluate("readerAtEnd()"))
            with p.expect_request(lambda r: "web.set_bookmark" in r.url and "finished=1" in r.post_data):
                p.evaluate("mainContent.scrollTop = mainContent.scrollHeight")
            with p.expect_request("**/activity") as activity:
                p.evaluate("window.dispatchEvent(new Event('pagehide'))")
            data = parse_qs(activity.value.post_data)
            self.assertTrue(any(5 in pages for _, _, pages in json.loads(data["segments"][0])))
            self.assertNotIn("partial_ends", data)
