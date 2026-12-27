"""Isolated reading-list launches across regular and immersive navigation."""
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1] / "cps"
SITE = "https://library.test"
NEXT = "/search/stored/1/2?query=abc"
READER = 'iframe[data-view="reader"]'
GALLERY = 'iframe[data-view="gallery"]'


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ReadingSourceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.chrome = cls.pw.chromium.launch(channel="chrome")
        cls.addClassCleanup(cls.chrome.close)
        cls.webkit = cls.pw.webkit.launch()
        cls.addClassCleanup(cls.webkit.close)

    def library(self, browser, immersive=False):
        page = browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        self.errors = []
        self.documents = []
        self.account = 7
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        body = f"""
            <header class="library-toolbar"><div class="library-title"><h2>Results</h2></div>
            <nav class="library-pager"><a rel="next" href="{NEXT}">Next</a></nav></header>
            <div id="row-grid">
                <article data-comic-gallery data-book-id="9"></article>
                <article data-comic-gallery data-book-id="5" hidden></article>
                <article data-book-id="6"></article>
                <article data-comic-gallery data-book-id="7"><a id="book" href="/book/7">7</a></article>
                <article data-comic-gallery data-book-id="8"><a id="resume" href="/read/8/cbz">8</a></article>
            </div>"""
        docs = {"/": body, "/search/stored/1/1": body, "/search/stored/1/2": "Next"}
        for number in (7, 8):
            docs[f"/book/{number}"] = f'<a id="read" href="/read/{number}/cbz">Read</a>'
            docs[f"/read/{number}/cbz"] = """
                <button id="go" onclick="CalibreReadingSource.select(8);
                    if (!(window.frameElement && parent.CalibreImmersive.continueReading(
                        window, '/read/8/cbz', '/book/8'))) location.replace('/read/8/cbz');">Go</button>
                <button id="gallery" onclick="if (!CalibreReadingSource.gallery('/book/8'))
                    location.replace('/book/8');">Gallery</button>
                <button id="back" onclick="CalibreReadingSource.back()">Back</button>
                <button id="more" onclick="CalibreReadingSource.more()">More</button>"""

        def serve(route):
            path = urlsplit(route.request.url).path
            if path in ("/static/js/reading-source.js", "/static/js/comic-immersive.js"):
                return route.fulfill(path=ROOT / path[1:])
            if path not in docs:
                return route.abort()
            self.documents.append(path)
            head = f"""<!doctype html>
                <script defer src="/static/js/reading-source.js" data-account="{self.account}"></script>"""
            if not path.startswith("/read/"):
                head += f'<script defer src="/static/js/comic-immersive.js" data-auto="{int(immersive)}"></script>'
            route.fulfill(body=head + docs[path], content_type="text/html")

        page.route("**/*", serve)
        page.goto(SITE + "/")
        return page

    def test_filtered_order_after_partial_navigation_and_replace(self):
        for browser in (self.chrome, self.webkit):
            with self.subTest(engine=browser.browser_type.name):
                page = self.library(browser)
                page.evaluate("""() => {
                    history.pushState({}, '', '/search/stored/1/1?query=abc');
                    document.querySelector('.library-title h2').textContent = 'New';
                }""")
                page.click("#book")
                page.click("#read")
                page.wait_for_url("**/read/7/cbz")
                self.assertEqual(page.evaluate("CalibreReadingSource.current(7)"),
                                 dict(ids=[9, 7, 8], index=1, label="New", paginated=True, hasMore=True))
                page.click("#go")
                page.wait_for_url("**/read/8/cbz")
                self.assertEqual(page.evaluate("CalibreReadingSource.current(8).index"), 2)
                self.assertEqual(self.documents, ["/", "/book/7", "/read/7/cbz", "/read/8/cbz"])
                page.click("#back")
                page.wait_for_url(SITE + "/search/stored/1/1?query=abc")
                self.assertFalse(self.errors)

    def test_page_navigation_is_explicit_and_account_scoped(self):
        page = self.library(self.chrome)
        page.click("#resume")
        page.wait_for_url("**/read/8/cbz")
        self.assertEqual(self.documents, ["/", "/read/8/cbz"])
        page.click("#more")
        page.wait_for_url(SITE + NEXT)
        page.goto(SITE + "/read/8/cbz")
        self.assertIsNone(page.evaluate("CalibreReadingSource.current(8)"))
        page.goto(SITE + "/")
        self.account = 8
        page.click("#resume")
        page.wait_for_url("**/read/8/cbz")
        self.assertIsNone(page.evaluate("CalibreReadingSource.current(8)"))
        self.assertFalse(self.errors)

    def test_direct_book_or_unrelated_link_cannot_revive_a_list(self):
        page = self.library(self.chrome)
        page.evaluate("""() => {
            document.querySelector('#book').onclick = (event) => event.preventDefault();
            document.body.insertAdjacentHTML('afterbegin', '<a id="other" href="/book/7">Other</a>');
        }""")
        page.click("#book")
        page.click("#other")
        page.click("#read")
        page.wait_for_url("**/read/7/cbz")
        self.assertIsNone(page.evaluate("CalibreReadingSource.current(7)"))
        self.assertFalse(self.errors)

    def test_immersive_next_book_does_not_prefetch_hidden_gallery(self):
        page = self.library(self.chrome, immersive=True)
        # Exercise the history-depth fallback used on older browsers.
        page.evaluate("Object.defineProperty(window, 'navigation', {value: null}); true")
        page.click("#book")
        gallery = page.frame_locator(GALLERY)
        reader = page.frame_locator(READER)
        # The link can be visible before the deferred script binds immersive navigation.
        read = gallery.locator("html.comic-embedded #read")
        read.click()
        reader.locator("#go").click()
        page.wait_for_url("**/read/8/cbz")
        reader.locator("#gallery").wait_for()
        self.assertEqual(self.documents, ["/", "/book/7", "/read/7/cbz", "/read/8/cbz"])
        reader.locator("#gallery").click()
        page.wait_for_url("**/book/8")
        read.click()
        reader.locator("#back").click()
        page.wait_for_url(SITE + "/")
        page.locator("dialog[open]").wait_for(state="hidden")
        self.assertEqual(self.documents[-2:], ["/book/8", "/read/8/cbz"])
        self.assertFalse(self.errors)
