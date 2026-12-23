"""Standalone header and history traversal against production list templates."""
import unittest
from urllib.parse import urlencode, urlsplit

if __package__:
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class HeaderReturnTest(unittest.TestCase):
    def test_return_to_filtered_results(self):
        params = dict(query="漫畫 & 日本語 + 100%", ai="1")
        source = SITE + "/search?" + urlencode(params)
        results = library_page(section="search", relevance=True, params=params)
        target = library_page()

        def respond(route):
            path = urlsplit(route.request.url).path
            if path.startswith("/newest/"):
                html = library_page(current=int(path.split("/")[-1]), endpoint="web.books_list")
                return route.fulfill(content_type="text/html", body=html)
            if route.request.is_navigation_request():
                html = results if path == "/search" else target
                return route.fulfill(content_type="text/html", body=html)
            return serve_library(route, "")

        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                options = dict(channel="chrome") if engine == pw.chromium else {}
                with self.subTest(engine=engine.name), engine.launch(**options) as browser:
                    page = browser.new_page(viewport=dict(width=390, height=650), has_touch=True)
                    page.set_default_timeout(5000)
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.route("**/*", respond)
                    page.goto(source)
                    back = page.locator("#library-nav .plexBack a")
                    self.assertEqual(back.evaluate("a => a.href"), SITE + "/web.index")
                    for width in (320, 390, 600, 834):
                        page.set_viewport_size(dict(width=width, height=650))
                        self.assertTrue(back.evaluate("""a => {
                            const {x, y, width, height} = a.getBoundingClientRect();
                            return width >= 44 && height >= 44 &&
                                a.contains(document.elementFromPoint(x + width/2, y + height/2));
                        }"""))
                    page.set_viewport_size(dict(width=390, height=650))
                    page.fill("[name=quick]", "Writer")
                    pane = page.locator(".col-sm-10:has(.library-results)")
                    pane.evaluate("p => p.scrollTop = 420")
                    page.locator("#row-grid .library-title-link").first.evaluate("a => a.click()")
                    page.wait_for_url("**/book/1")
                    self.assertEqual(back.evaluate("a => a.href"), source)
                    back.tap()
                    page.wait_for_url(source)
                    self.assertEqual(page.input_value("[name=quick]"), "Writer")
                    self.assertEqual(pane.evaluate("p => p.scrollTop"), 420)
                    page.goto(SITE + "/book/2", referer="https://foreign.test/other")
                    self.assertEqual(back.evaluate("a => a.href"), SITE + "/web.index")
                    # Partial paging owns its history. The new header must not
                    # issue a second back or navigate a full document.
                    first = SITE + "/newest/new/7/1"
                    page.goto(first)
                    page.evaluate("window.original = document.querySelector('#library-nav')")
                    page.locator(".library-toolbar a[rel=next]").click()
                    page.wait_for_url("**/newest/new/7/2?*")
                    back.tap()
                    page.wait_for_url(first)
                    page.wait_for_function("document.querySelector('.library-counter b')?.innerText === '1'")
                    self.assertTrue(page.evaluate("window.original === document.querySelector('#library-nav')"))
                    self.assertEqual(errors, [])
