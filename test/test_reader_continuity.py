"""Real reader, list and end panel with delayed progress acknowledgement."""
import threading
import unittest

from flask import before_render_template, request
from werkzeug.serving import make_server

try:
    from . import test_reader_rendering as rendering
except ImportError:
    import test_reader_rendering as rendering


@unittest.skipUnless(rendering.sync_playwright, "Requires Playwright")
class ReaderContinuityTest(unittest.TestCase):
    def test_handoff(self):
        app = rendering.fixture(rendering.sample_book(), [])
        prefs = dict(direction=0, fitMode=66, prefetch=4, pageDisplay=0)

        @app.get("/list")
        def listing():
            return """
                <script defer src="/static/js/reading-source.js" data-account="7"></script>
                <header class="library-toolbar"><div class="library-title"><h2>Results</h2></div>
                <nav class="library-pager"><a href="/list?page=2" rel="next">Next</a></nav></header>
                <div id="row-grid"><article data-book-id="7" data-comic-gallery><a href="/read/7/cbz?p=12">7</a></article>
                <article data-book-id="8" data-comic-gallery><a href="/read/8/cbz">8</a></article></div>"""

        @app.get("/read/<int:bid>/cbz")
        def comic(bid):
            return app.view_functions["reader"]()

        @app.get("/book/<int:bid>")
        def gallery(bid):
            return (f'<script defer src="/static/js/reading-source.js" data-account="7"></script>'
                    f'<a href="/read/{bid}/cbz">Resume</a>')

        @before_render_template.connect_via(app)
        def signed_in(sender, template, context, **extra):
            url = context["url_for"]
            context["url_for"] = lambda name, **kw: (
                f"/book/{kw['book_id']}" if name == "web.show_book" else url(name, **kw))
            context["g"]["user"].update(id=7, is_authenticated=True, is_anonymous=False)
            context.update(comicfile=str(request.view_args["bid"]), reader_visit=123, comic_revision="v1",
                           comic_base="0:0", reader_preferences=dict(account=7, url="/prefs", settings=prefs))

        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=rendering.QuietHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with rendering.sync_playwright() as pw:
            for engine, args in ((pw.chromium, {"channel": "chrome"}), (pw.webkit, {})):
                with self.subTest(engine=engine.name), engine.launch(**args) as browser:
                    self.exercise(browser.new_page(), f"http://127.0.0.1:{server.server_port}", prefs)

    def exercise(self, page, url, prefs):
        held, lists, errors = [], [], []
        page.set_default_timeout(6500)
        page.on("pageerror", lambda e: errors.append(str(e)))

        def resolve(route):
            lists.append(route)
            if len(lists) == 1:
                return
            reply(route)

        def reply(route):
            route.fulfill(json=dict(items=[
                dict(id=n, title=f"Comic {n}", read=f"/read/{n}/cbz", gallery=f"/book/{n}", pages=12)
                for n in (7, 8)]))

        def bookmark(route):
            if len(held) < 2 and route.request.method == "POST":
                held.append(route)
            else:
                route.fulfill(status=201, body="")

        page.route("**/prefs", lambda r: r.fulfill(json=dict(account=7, settings=prefs)))
        page.route("**/web.set_bookmark*", bookmark)
        page.route("**/web.reader_next*", resolve)
        page.goto(url + "/list")
        with page.expect_request("**/web.set_bookmark"):
            page.locator("article a").first.click()
        page.wait_for_function("savedPage === 11 && readerAtEnd()")
        self.assertEqual(page.evaluate("settings.autoClose"), 2)
        # Control the observer's timing independently of the runner's frame rate.
        page.evaluate("calibre.endPanelActivity(true)")
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(100)
        self.assertFalse(page.is_visible("#reader-end"))
        self.assertEqual(lists, [])
        with page.expect_request("**/web.reader_next*"):
            held[0].fulfill(status=201, headers={"X-Comic-Finished": "0"}, body="")
        with page.expect_request("**/web.set_bookmark"):
            page.evaluate("readerProgress.observe(12)")
        reply(lists[0])
        page.wait_for_timeout(100)
        self.assertFalse(page.is_visible("#reader-end"))
        held[1].fulfill(status=201, headers={"X-Comic-Finished": "0"}, body="")
        page.wait_for_selector("#reader-end[open]")
        self.assertEqual(page.inner_text("#end-next-title"), "Comic 8")
        self.assertEqual(page.inner_text("#end-state"), "Last page")
        self.assertTrue(page.is_visible("#end-sync"))
        page.keyboard.press("Escape")
        page.wait_for_selector("#reader-end", state="hidden")
        page.evaluate("settings.autoClose = 3")
        page.keyboard.press("ArrowRight")
        page.wait_for_url(url + "/read/8/cbz")
        page.wait_for_function("savedPage === 0")
        self.assertEqual(page.evaluate("CalibreReadingSource.current(8).index"), 1)
        if page.context.browser.browser_type.name == "webkit":
            page.evaluate("toggleReaderControls(true)")
            page.click("#closeTab")
        else:
            page.keyboard.press("Escape")
        page.wait_for_url(url + "/book/8")
        self.assertEqual(page.evaluate("CalibreReadingSource.current(8)?.index"), 1)
        page.click("a")
        page.wait_for_url(url + "/read/8/cbz")
        page.wait_for_function("savedPage === 0")
        self.assertEqual(page.evaluate("CalibreReadingSource.current(8).index"), 1)
        page.evaluate("currentImage = 11; pageDisplayUpdate()")
        page.wait_for_function("readerAtEnd()")
        page.keyboard.press("ArrowRight")
        page.wait_for_selector("#end-more")
        page.click("#end-back")
        page.wait_for_url(url + "/list")
        page.evaluate("""document.querySelector('#row-grid').dataset.readingOrder = '7,8'""")
        page.locator("article a").first.click()
        page.wait_for_url(url + "/read/7/cbz?p=12")
        page.wait_for_function("savedPage === 11 && readerAtEnd()")
        page.evaluate("settings.autoClose = 3")
        page.keyboard.press("ArrowRight")
        page.wait_for_url(url + "/read/8/cbz?source=collection")
        self.assertEqual(errors, [])
