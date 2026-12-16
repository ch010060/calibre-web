"""NF-5 page reuse, with synthetic images, a real ZIP, and the production reader."""
import threading
import unittest
from zipfile import ZipFile
from flask import request, render_template
from werkzeug.serving import make_server

if __package__:
    from . import test_archive_replacement as archive, test_reader_rendering as reader
else:
    import test_archive_replacement as archive
    import test_reader_rendering as reader


class GalleryWarmTest(unittest.TestCase):
    def setUp(self):
        archive.ArchiveReplacementTest.setUp(self)
        self.images = archive.ArchiveReplacementTest.replace(self, ["red", "blue", "lime", "white", "black"])
        self.revision = archive.web.archive_version(self.path)
        archive.web.current_user.id = 7
        archive.web.current_user.is_anonymous = False

    def test_private_versioned_originals(self):
        url = "/original/1?account=7&warm=" + self.revision
        response = self.client.get(url)
        self.assertEqual(response.data, self.images[0])
        self.assertIn("X-Comic-CRC32", response.headers)
        self.assertTrue(response.cache_control.private)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(self.client.get(url + "&remaining=1").status_code, 204)
        exact = self.client.get(url + f"&remaining={len(self.images[0])}")
        self.assertEqual(exact.status_code, 200)
        self.assertEqual(exact.data, self.images[0])
        self.assertEqual(self.client.get(url.replace("account=7", "account=8")).status_code, 404)
        archive.ArchiveReplacementTest.replace(self, ["blue"])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get("/original/1").data, self.images[1])

    def test_warm_order_matches_reader_without_padded_numbers(self):
        with ZipFile(self.path, "a") as comic:
            comic.writestr("10.png", self.images[0])
            comic.writestr("__MACOSX/0.png", self.images[0])
            comic.writestr("._0.png", self.images[0])
        revision = archive.web.archive_version(self.path)
        for page, expected in enumerate(self.images + [self.images[0]], 1):
            result = self.client.get(f"/original/{page}?account=7&warm={revision}")
            self.assertEqual(result.data, expected)

    def start(self):
        self.access = []
        self.saves = []
        app = reader.fixture(self.path.read_bytes(), self.saves)
        app.add_url_rule("/original/<int:page>", defaults={"book_id": 17}, view_func=archive.web.page_original)

        @app.before_request
        def observe():
            if request.path.startswith("/original/") or request.path == "/web.serve_book":
                self.access.append((request.path, request.headers.get("Range")))

        @app.route("/gallery")
        def gallery():
            count = request.args.get("count", 2, type=int)
            cards = "".join(f'<a data-page="{n}"></a>' for n in range(2, len(self.images) + 1))
            return """<!doctype html><body class="book blur">
                <div id="thumbs-grid" data-book-id="17">
                <a data-page="1" href="/read"><img src="/tiny">Open</a>
                %s</div>
                <script defer src="/static/js/comic-prefetch.js" data-original="/original/1"
                data-revision="%s" data-gallery='{"account":7,"count":%d}'></script>""" % (
                    cards, self.revision, count)

        @app.route("/tiny")
        def tiny():
            return self.images[0], {"Content-Type": "image/png"}

        @app.route("/read", endpoint="warm_reader")
        def read():
            def url(endpoint, **values):
                if endpoint == "static":
                    return "/static/" + values["filename"]
                if endpoint == "web.page_original":
                    return "/original/1"
                return "/" + endpoint

            return render_template("readcbr.html", title="Example", comicfile="17", extension="cbz",
                                   bookmark=None, g={"user": {"is_authenticated": True}}, url_for=url, _=str,
                                   reader_preferences=dict(account=7, settings=dict(prefetch=2), url="/preferences"),
                                   comic_revision=self.revision, csrf_token=lambda: "")

        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=reader.QuietHandler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/gallery"
        pw = reader.sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(channel="chrome", headless=True)
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.set_default_timeout(6500)
        return page

    @unittest.skipUnless(reader.sync_playwright, "Browser checks require Playwright")
    def test_gallery_uses_full_account_window_on_ipad(self):
        self.images = archive.ArchiveReplacementTest.replace(self, ["blue"] * 21)
        self.revision = archive.web.archive_version(self.path)
        page = self.start()
        page.add_init_script("""(() => {
            const mode = new URL(location.href).searchParams.get("device");
            Object.defineProperties(navigator, {
                deviceMemory: {value: undefined},
                userAgent: {value: mode === "ipad" ? "Mozilla/5.0 (iPad)" : "Mozilla/5.0 (Macintosh)"},
                platform: {value: mode === "ipad" ? "iPad" : "MacIntel"},
                maxTouchPoints: {value: mode === "desktop" ? 0 : 5},
                connection: {value: {effectiveType: "4g", downlink: mode === "desktop" ? 100 : 2}}
            });
        })()""")
        for device, count in (("ipad", 0), ("ipad", 5), ("mac-touch", 20), ("desktop", 5)):
            with self.subTest(device=device, count=count):
                self.access.clear()
                page.goto(f"{self.url}?device={device}&count={count}")
                if count:
                    page.wait_for_function(
                        "n => JSON.parse(sessionStorage.getItem('comic-warm-v1'))?.pages.length === n", arg=count)
                else:
                    page.wait_for_timeout(550)
                self.assertEqual(self.access, [(f"/original/{n}", None) for n in range(1, count + 1)])
                self.assertEqual(self.saves, [])
                page.evaluate("sessionStorage.clear()")

    @unittest.skipUnless(reader.sync_playwright, "Browser checks require Playwright")
    def test_reader_reuses_originals(self):
        page = self.start()
        page.goto(self.url)
        page.wait_for_function("JSON.parse(sessionStorage.getItem('comic-warm-v1'))?.pages.length === 2")
        self.assertEqual(self.saves, [])
        self.assertEqual(self.access, [("/original/1", None), ("/original/2", None)])
        page.locator("a").first.click()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        page.wait_for_function("window.__kthoomRenderStats.prefetchPrepared > 0")
        ranges = [r for _, r in self.access if r and not r.startswith("bytes=-")]
        self.assertTrue(any(r and r.startswith("bytes=-") for _, r in self.access))
        self.assertEqual(sum(path.startswith("/original/") for path, _ in self.access), 2)
        # ZIP local records for pages 1 and 2 start before the first two uncompressed PNGs end.
        for value in ranges:
            self.assertGreaterEqual(int(value[6:].split("-")[0]), sum(map(len, self.images[:2])))

    @unittest.skipUnless(reader.sync_playwright, "Browser checks require Playwright")
    def test_reader_maps_warm_entries_by_offset_when_punctuation_sorts_differently(self):
        with ZipFile(self.path, "w") as comic:
            for name, image in zip(("0.png", "0_1.png", "1.png", "2.png", "3.png"), self.images):
                comic.writestr(name, image)
        self.revision = archive.web.archive_version(self.path)
        page = self.start()
        page.goto(self.url)
        page.wait_for_function("JSON.parse(sessionStorage.getItem('comic-warm-v1'))?.pages.length === 2")
        self.assertEqual(page.evaluate("JSON.parse(sessionStorage.getItem('comic-warm-v1')).pages[0].offset"), 0)
        page.locator("a").first.click()
        page.wait_for_function("window.__kthoomRenderStats?.prefetchPrepared >= 2")
        with ZipFile(self.path) as comic:
            third = comic.getinfo("1.png").header_offset
        ranges = [r for _, r in self.access if r and not r.startswith("bytes=-")]
        self.assertTrue(ranges)
        self.assertTrue(all(int(value[6:].split("-")[0]) >= third for value in ranges))

    @unittest.skipUnless(reader.sync_playwright, "Browser checks require Playwright")
    def test_first_thumbnail_takes_priority(self):
        page = self.start()
        held = []
        page.route("**/tiny", lambda route: held.append(route))
        page.goto(self.url, wait_until="domcontentloaded")
        page.wait_for_timeout(450)
        self.assertFalse(self.access)
        held[0].fulfill(body=self.images[0], content_type="image/png")
        page.wait_for_function("JSON.parse(sessionStorage.getItem('comic-warm-v1'))?.pages.length === 2")
        self.assertEqual(self.access, [("/original/1", None), ("/original/2", None)])

    @unittest.skipUnless(reader.sync_playwright, "Browser checks require Playwright")
    def test_unavailable_storage_falls_back_to_zip(self):
        page = self.start()
        page.add_init_script("Object.defineProperty(window, 'indexedDB', {get(){throw new Error('disabled')}})")
        page.goto(self.url)
        page.wait_for_timeout(550)
        self.assertFalse(self.access)
        page.locator("a").first.click()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        self.assertTrue(any(r and r.startswith("bytes=0-") for _, r in self.access))

    @unittest.skipUnless(reader.sync_playwright, "Browser checks require Playwright")
    def test_receipt_changes_fall_back_to_zip(self):
        page = self.start()
        for change in ("item.pages[0].crc ^= 1", "item.account++", "item.expires = 0", "item.pages = [null]"):
            self.access.clear()
            page.goto(self.url)
            page.wait_for_function("JSON.parse(sessionStorage.getItem('comic-warm-v1'))?.pages.length === 2")
            page.evaluate("""() => {
                const key = 'comic-warm-v1', item = JSON.parse(sessionStorage.getItem(key));
                %s;
                sessionStorage.setItem(key, JSON.stringify(item));
            }""" % change)
            page.locator("a").first.click()
            page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
            self.assertTrue(any(r and r.startswith("bytes=0-") for _, r in self.access), change)
            page.evaluate("sessionStorage.clear()")

    @unittest.skipUnless(reader.sync_playwright, "Browser checks require Playwright")
    def test_save_data_never_warms(self):
        page = self.start()
        page.add_init_script("Object.defineProperty(navigator,'connection',{value:{saveData:true}})")
        page.goto(self.url)
        page.wait_for_timeout(550)
        self.assertEqual(self.access, [])
        self.assertEqual(self.saves, [])
