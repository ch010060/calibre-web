"""Exercise the opt-in discovery panel on the real gallery template."""
import unittest
from urllib.parse import parse_qs, urlsplit

if __package__:
    from .test_gallery_toolbar import ROOT, book_page, sync_playwright
else:
    from test_gallery_toolbar import ROOT, book_page, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class GalleryDiscoveryTest(unittest.TestCase):
    def test_discovery(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                with self.subTest(engine=engine.name):
                    browser = engine.launch(**({"channel": "chrome"} if engine.name == "chromium" else {}))
                    try:
                        self.exercise(browser)
                    finally:
                        browser.close()

    def exercise(self, browser):
        page = browser.new_page(viewport=dict(width=1440, height=960))
        page.set_default_timeout(5000)
        state = dict(status="new", page=0, total=18)
        html = book_page(["cbz"], thumbnails=True, title="Summer", pages=18, hub=state, discovery=True)
        errors, calls, held = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def book(i):
            return dict(title=f"Book {i}", id=i, url=f"/book/{i}", cover=f"/cover/{i}/sm?c=rev",
                        author=f"Name {i}", kind="畫集", lang="jpn" if i % 2 else "zho", reason="同原作")

        def serve(route):
            url = urlsplit(route.request.url)
            if url.path == "/book/7":
                return route.fulfill(content_type="text/html", body=html)
            if url.path.startswith("/static/"):
                return route.fulfill(path=ROOT / url.path.lstrip("/"))
            if url.path == "/web.discovery/7":
                calls.append(parse_qs(url.query))
                held.append(route)
                return
            if url.path == "/web.gallery_status":
                return route.fulfill(json=state)
            if url.path == "/web.gallery_related":
                calls.append("fallback")
                return route.fulfill(json=dict(authors=[], similar=[book(30)]))
            if url.path == "/favorites":
                return route.fulfill(json=dict(items=[dict(id=1, page=3, name="3", wide=False)], revision="1"))
            if route.request.resource_type == "image":
                return route.fulfill(content_type="image/svg+xml",
                                     body='<svg xmlns="http://www.w3.org/2000/svg" width="300" height="460"/>')
            route.fulfill(status=204)

        def pending():
            # Playwright's request event may precede interception by the route handler.
            for _ in range(100):
                if held:
                    return held.pop()
                page.wait_for_timeout(10)
            self.fail("Expected a pending discovery request")

        def positions():
            result = []
            for w in (1440, 1366, 1024, 834, 393, 320):
                page.set_viewport_size(dict(width=w, height=970))
                result.append(page.evaluate("""async () => {
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    return ['.gh-status progress', '.gh-buttons', '#thumbs-grid'].map(selector => {
                        const r = document.querySelector(selector).getBoundingClientRect();
                        return [r.x, r.y, r.width];
                    });
                }"""))
                self.assertLessEqual(page.locator("#gallery-hub").evaluate("e=>e.scrollWidth-e.clientWidth"), 1)
            return result

        page.route("**/*", serve)
        page.add_init_script("""{
            const fetch = window.fetch;
            window.fetch = (url, options) => {
                if (String(url).includes('/web.discovery/')) window.discoverySignal = options.signal;
                return fetch(url, options);
            };
        }""")
        html += '<style id="offscreen">.gh-discover {transform: translateY(4000px)}</style>'
        page.goto("http://gallery.test/book/7")
        page.wait_for_timeout(1000)
        self.assertEqual(calls, [])
        with page.expect_request("**/web.discovery/7?*"):
            page.evaluate("document.getElementById('offscreen').remove()")
        before = positions()
        self.assertEqual(calls, [dict(account=["1"], limit=["6"], offset=["0"])])
        pending().fulfill(json=dict(authors=[dict(name="Writer", id=2, count=2, books=[book(8)])],
                                    same=[book(i) for i in range(10, 16)], similar=[book(21)],
                                    more=dict(same=True, similar=False)))
        page.wait_for_selector(".gh-more")
        self.assertEqual(before, positions())
        for width in (320, 393, 834, 1024, 1366, 1600, 3840):
            page.set_viewport_size(dict(width=width, height=970))
            available = page.locator("#gallery-hub").evaluate("e => e.clientWidth")
            parent = ".page-thumbnails" if available <= 900 else "#gallery-hub"
            page.wait_for_selector(parent + " > .gh-discover")
            if available <= 900:
                self.assertTrue(page.evaluate("""() => document.querySelector('.gh-discover')
                    .getBoundingClientRect().top >= document.querySelector('#thumbs-grid').getBoundingClientRect().bottom"""))
            images = page.locator(".gh-discover .gh-cards img:visible")
            self.assertEqual(images.count(), 2 if available <= 620 else 3, width)
            covers = images.evaluate_all("nodes => nodes.map(n => n.getBoundingClientRect())")
            self.assertEqual(len({r['y'] for r in covers}), 1)
            self.assertGreaterEqual(min(r["width"] for r in covers), 92)
            if width == 3840:
                self.assertEqual(covers[0]["width"], 222)
                page.wait_for_function("""() => document.querySelector('.gh-discover .gh-cards img')
                    .currentSrc.endsWith('/md?c=rev')""")
            self.assertLessEqual(page.locator(".gh-discover").evaluate("e=>e.scrollHeight-e.clientHeight"), 1)
        page.set_viewport_size(dict(width=320, height=970))
        page.click(".gh-more")
        self.assertEqual(page.locator(".gh-results a").count(), 6)
        page.click(".gh-filters button")
        self.assertTrue(page.is_visible(".gh-dense"))
        page.select_option(".gh-filters select:first-of-type", "jpn")
        self.assertEqual(page.locator(".gh-results a").count(), 3)
        page.fill(".gh-filters input", "Name 11")
        self.assertEqual(page.locator(".gh-results a").count(), 1)
        page.fill(".gh-filters input", "")
        with page.expect_request("**/web.discovery/7?*"):
            page.click(".gh-result-info button")
        self.assertTrue(page.is_disabled(".gh-result-info button"))
        more = pending()
        self.assertEqual(calls[-1], dict(account=["1"], limit=["24"], offset=["6"]))
        more.fulfill(json=dict(same=[book(15), book(17)], similar=[], more=dict(same=False, similar=False)))
        page.wait_for_selector(".gh-result-info button", state="hidden")
        self.assertEqual(page.locator(".gh-results a").count(), 4)
        self.assertLessEqual(page.locator(".gh-dialog").evaluate("e=>e.scrollWidth-e.clientWidth"), 1)
        page.click(".gh-dialog .gh-switches button:first-child")
        self.assertEqual(page.get_attribute(".gh-result-info a", "href"), "http://gallery.test/web.books_list/2")
        page.click(".gh-dialog .gh-switches button:last-child")
        self.assertEqual(page.get_attribute(".gh-results a", "href"), "/book/21")
        page.keyboard.press("Escape")
        page.wait_for_selector(".gh-dialog", state="hidden")
        page.wait_for_selector('.gh-discover a[href="/book/21"]')
        self.assertEqual(page.get_attribute(".gh-discover .gh-cards a", "href"), "/book/21")
        with page.expect_request("**/web.discovery/7?*"):
            page.evaluate("window.dispatchEvent(new Event('calibre-comic-return'))")
        pending().fulfill(status=500)
        page.wait_for_selector(".gh-more")
        self.assertEqual(calls[-1], "fallback")
        self.assertEqual(page.get_attribute(".gh-discover a", "href"), "/book/30")
        with page.expect_request("**/web.discovery/7?*"):
            page.evaluate("window.dispatchEvent(new Event('calibre-comic-return'))")
        page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        self.assertTrue(page.evaluate("window.discoverySignal.aborted"))
        pending().abort()
        self.assertEqual(page.locator(".gh-discover a").count(), 0)
        state["total"] = 132
        html = book_page(["cbz"], thumbnails=True, title="Long", pages=132, hub=state, discovery=True)
        calls.clear()
        page.goto("http://gallery.test/book/7?long")
        page.wait_for_selector(".gh-continuous")
        page.wait_for_timeout(900)
        self.assertEqual(calls, [])
        self.assertTrue(page.is_hidden(".page-thumbnails > .gh-discover"))
        page.wait_for_function("""() => {
            const pane = document.querySelector('.comic-pane');
            pane.scrollTop = pane.scrollHeight;
            return document.querySelectorAll('#thumbs-grid > *').length === 132;
        }""")
        page.locator(".gh-discover").scroll_into_view_if_needed()
        pending().fulfill(json=dict(authors=[], same=[book(10)], similar=[], more=dict(same=False, similar=False)))
        page.wait_for_selector(".page-thumbnails > .gh-discover .gh-more")
        page.click("#favorite-pages [role=group] button:nth-child(2)")
        page.wait_for_function("document.querySelector('#thumbs-grid').childElementCount === 1")
        self.assertTrue(page.is_visible(".page-thumbnails > .gh-discover .gh-more"))
        self.assertEqual(len(calls), 1)
        page.unroute_all(behavior="wait")
        self.assertFalse(errors)
        page.close()
