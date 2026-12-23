"""Exercise the installed worker in disposable browser profiles, without a library."""
from pathlib import Path
from threading import Thread
from unittest import TestCase

from flask import Flask, render_template, request
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server


class OfflineTest(TestCase):
    def setUp(self):
        app = Flask(__name__, root_path=str(Path(__file__).resolve().parents[1] / "cps"))
        self.fail_install = False
        self.requests = []

        @app.before_request
        def observe():
            self.requests.append(request.path)
            if self.fail_install and request.path == "/static/offline.html":
                return "private", 200, {"Cache-Control": "private, no-store"}

        @app.get("/sw.js")
        def worker():
            return app.send_static_file("sw.js")

        @app.get("/start")
        def start():
            return "<!doctype html><title>Start</title>"

        @app.get("/library")
        def library():
            return render_template("pwa_head.html")

        @app.get("/reader")
        def reader():
            return render_template("pwa_head.html", pwa_reader=True) + "<title>Reader</title>"

        @app.get("/static/transient.js")
        def transient():
            return "response", 404 if self.requests.count(request.path) == 1 else 200

        @app.get("/search")
        def search():
            return "results", 200, {"Cache-Control": "private, no-store"}

        @app.get("/static/js/kthoom-layout.js")
        def layout():
            version = request.args["q"]
            policy = "private, no-store" if version == "ddddddd" else "public, immutable"
            return version, {"Content-Type": "text/javascript", "Cache-Control": policy}

        server = make_server("127.0.0.1", 0, app, threaded=True)
        self.addCleanup(server.server_close)
        self.base = f"http://127.0.0.1:{server.server_port}"
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

    def exercise(self, browser):
        page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
        page.set_default_timeout(8000)
        page.goto(self.base + "/start")
        page.evaluate("""async () => {
            await caches.open('another-app');
            await caches.open('calibre-web-v2');
        }""")
        page.goto(self.base + "/library")
        page.wait_for_function("!!navigator.serviceWorker.controller")
        page.wait_for_function("navigator.serviceWorker.controller.state === 'activated'")
        self.assertEqual(sorted(page.evaluate("caches.keys()")), ["another-app", "calibre-web-offline-v3"])
        self.assertNotIn("/", self.requests)
        dynamic = []
        page.on("response", lambda r: dynamic.append(r.from_service_worker)
                if r.url.endswith(("/search", "/static/transient.js", "/static/sw.js")) else None)
        self.assertEqual(page.evaluate("""async () => {
            const statuses = [];
            for (const url of ['/static/transient.js', '/static/transient.js', '/search', '/search']) {
                statuses.push((await fetch(url, {cache: 'no-store'})).status);
            }
            statuses.push((await fetch('/static/sw.js', {headers: {Range: 'bytes=0-3'}})).status);
            return statuses;
        }"""), [404, 200, 200, 200, 206])
        self.assertEqual(dynamic, [False] * 5)
        self.assertEqual(self.requests.count("/search"), 2)
        self.assertEqual(page.evaluate("""async () => {
            const cache = await caches.open('calibre-web-offline-v3');
            return (await cache.keys()).map(r => new URL(r.url).pathname);
        }"""), ["/static/offline.html"])
        # Worker imports have bounded slots. A changed version must never receive old bytes.
        for version in ("aaaaaaa", "bbbbbbb", "ddddddd"):
            self.assertEqual(page.evaluate("""async v =>
                (await fetch('/static/js/kthoom-layout.js?q=' + v)).text()""", version), version)
            if version != "ddddddd":
                page.wait_for_function("""async v =>
                    (await caches.match('/static/js/kthoom-layout.js'))?.url.endsWith('?q=' + v)""",
                    arg=version)
        self.assertEqual(page.goto(self.base + "/missing").status, 404)
        page.context.set_offline(True)
        self.assertEqual(page.evaluate("""async () =>
            (await fetch('/static/js/kthoom-layout.js?q=bbbbbbb')).text()"""), "bbbbbbb")
        self.assertEqual(page.evaluate("""async () =>
            (await (await caches.open('calibre-web-offline-v3')).keys()).length"""), 2)
        url = self.base + "/reader?page=7"
        self.assertTrue(page.goto(url).from_service_worker)
        self.assertEqual(page.locator("h1").inner_text(), "無法連線至書庫")
        for width, height in [(390, 844), (844, 390), (834, 1194), (1194, 834)]:
            page.set_viewport_size({"width": width, "height": height})
            self.assertTrue(page.evaluate("""() => {
                const b = document.querySelector('button').getBoundingClientRect();
                return b.height >= 44 && b.bottom <= innerHeight && document.body.scrollWidth <= innerWidth;
            }"""))
        page.context.set_offline(False)
        with page.expect_navigation():
            page.get_by_role("button", name="重新連線").tap()
        self.assertEqual((page.url, page.title()), (url, "Reader"))
        self.assertEqual(page.locator("link[rel=manifest]").count(), 0)
        self.assertTrue(page.evaluate("!!navigator.serviceWorker.controller"))

    def test_navigation_and_retry(self):
        with sync_playwright() as pw:
            for engine, options in [(pw.chromium, {"channel": "chrome"}), (pw.webkit, {})]:
                with self.subTest(engine=engine.name), engine.launch(**options) as browser:
                    self.requests.clear()
                    self.exercise(browser)

    def test_private_install_response_is_never_replayed(self):
        self.fail_install = True
        with sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
            page = browser.new_page()
            page.goto(self.base + "/library")
            page.wait_for_function("!!navigator.serviceWorker.controller", timeout=8000)
            page.context.set_offline(True)
            self.assertEqual(page.goto(self.base + "/reader?offline").status, 503)
            self.assertNotIn("private", page.locator("body").inner_text())
