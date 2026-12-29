"""Continuous thumbnail navigation in the actual standalone gallery."""
import unittest
from urllib.parse import parse_qs, urlsplit

if __package__:
    from .test_gallery_toolbar import ROOT, book_page, sync_playwright
else:
    from test_gallery_toolbar import ROOT, book_page, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class GalleryScrollTest(unittest.TestCase):
    def test_visible_thumbnail_recovery(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                with self.subTest(engine=engine.name):
                    browser = engine.launch(**({"channel": "chrome"} if engine.name == "chromium" else {}))
                    try:
                        self.recovery(browser)
                    finally:
                        browser.close()

    def recovery(self, browser):
        page = browser.new_page(viewport=dict(width=2560, height=1800))
        page.set_default_timeout(5000)
        state = dict(status="reading", page=1, total=64, when=None)
        html = book_page(["cbz"], title="Recovery", pages=64, thumbnails=True, hub=state)
        attempts, held, errors, favorites = {}, [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        hold = True

        def success(route):
            route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="160" height="230"/>')

        def serve(route):
            url = urlsplit(route.request.url)
            if url.path == "/book/7":
                return route.fulfill(content_type="text/html", body=html)
            if url.path.startswith("/static/"):
                return route.fulfill(path=ROOT / url.path[1:])
            if url.path == "/favorites":
                return route.fulfill(json=dict(items=[dict(id=35, page=3, name="3", wide=False)], revision="1"))
            if url.path == "/web.favorite_thumb":
                favorites.append(parse_qs(url.query))
                if len(favorites) == 1:
                    return route.fulfill(status=503)
            if url.path == "/web.gallery_status":
                return route.fulfill(json=state)
            if url.path == "/web.gallery_related":
                return route.fulfill(json=dict(authors=[], similar=[]))
            query = parse_qs(url.query)
            if url.path.startswith("/web.page_thumb/") and query.get("w") == ["160"]:
                number = int(url.path.split("/")[-1])
                calls = attempts.setdefault(number, [])
                calls.append(query)
                if number in (*range(1, 9), 29):
                    if len(calls) == 1:
                        return route.abort() if number == 6 else route.fulfill(status=503)
                    if hold:
                        held.append(route)
                        return
                    if number == 29 and len(calls) == 2:
                        return route.fulfill(status=503)
            success(route)

        page.route("**/*", serve)
        page.goto("http://gallery.test/book/7", wait_until="domcontentloaded")
        page.wait_for_selector("#thumbs-grid [data-page='29']")
        page.wait_for_function("""() => document.querySelectorAll('#thumbs-grid img[src*="retry="]').length >= 6""")
        page.wait_for_timeout(300)
        self.assertEqual(len(held), 6)
        hold = False
        for route in held:
            if urlsplit(route.request.url).path.endswith("/29"):
                route.fulfill(status=503)
            else:
                success(route)
        page.wait_for_function("""() => [...document.querySelectorAll('#thumbs-grid img')].slice(0,8)
            .every(i => i.naturalWidth > 0) && document.querySelector('[data-page="29"] img').src.includes('retry=')""")
        page.wait_for_timeout(1200)
        for number in (*range(1, 9), 29):
            first, retry = attempts[number]
            self.assertEqual(retry["c"], first["c"])
            self.assertEqual(retry["account"], ["1"])
        self.assertEqual(page.locator(".gh-retry").count(), 1)
        page.locator(".gh-retry").click()
        page.wait_for_function("""document.querySelector('[data-page="29"] img').naturalWidth > 0""")
        self.assertEqual(len(attempts[29]), 3)
        self.assertEqual(attempts[29][-1]["account"], ["1"])

        # No timer from a previous page lifetime may fire after a history return.
        attempts.clear()
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("document.querySelectorAll('.gh-retry').length === 9")
        page.evaluate("""() => {
            window.dispatchEvent(new Event("pagehide"));
            window.dispatchEvent(new Event("pageshow"));
            const button = document.querySelector(".gh-retry");
            button.click();
            button.click();
        }""")
        page.wait_for_timeout(1100)
        self.assertEqual(len(attempts[1]), 2)
        self.assertEqual(attempts[1][-1]["account"], ["1"])
        self.assertEqual(sum("retry" in q for calls in attempts.values() for q in calls), 1)
        # Saved snapshots have their own identity and remain manual-only.
        tabs = page.locator("#favorite-pages [role=group] button")
        tabs.last.click()
        page.wait_for_selector("#thumbs-grid a[href*='favorite=35']")
        page.wait_for_selector(".gh-retry")
        page.wait_for_timeout(1000)
        self.assertEqual(favorites, [{}])
        page.locator(".gh-retry").click()
        page.wait_for_function("""document.querySelector('[data-page="3"] img').naturalWidth > 0""")
        self.assertEqual(set(favorites[1]), {"retry"})
        tabs.first.click()
        page.wait_for_function("""document.querySelector('[data-page="1"] img')?.naturalWidth > 0""")
        self.assertEqual(errors, [])

    def test_long_gallery(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                with self.subTest(engine=engine.name):
                    browser = engine.launch(**({"channel": "chrome"} if engine.name == "chromium" else {}))
                    try:
                        self.exercise(browser)
                    finally:
                        browser.close()

    def exercise(self, browser):
        page = browser.new_page(viewport=dict(width=1024, height=1366), has_touch=True)
        page.set_default_timeout(5000)
        state = dict(status="reading", page=680, total=806, when=None)
        html = book_page(["cbz"], title="Long", pages=806, thumbnails=True, hub=state)
        errors, requests, counts = [], [], []
        stars = [dict(id=1000 + n, page=n, name=str(n), wide=n == 145) for n in range(3, 601, 2)]
        page.on("pageerror", lambda error: errors.append(str(error)))

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/shelf":
                return route.fulfill(content_type="text/html", body="""<!doctype html>
                    <link rel="stylesheet" href="/static/css/comic-immersive.css">
                    <script defer src="/static/js/comic-immersive.js" data-auto="1"></script>
                    <a href="/book/7" data-comic-gallery>Open</a>""")
            if path in ("/book/7", "/book/8"):
                return route.fulfill(content_type="text/html", body=html.replace(
                    'data-book-id="7"', f'data-book-id="{path[-1]}"'))
            if path == "/short":
                return route.fulfill(content_type="text/html", body=html.replace(
                    'data-page-count="806"', 'data-page-count="0"'))
            if path == "/web.page_count":
                counts.append(route)
                return
            if path.startswith("/static/"):
                return route.fulfill(path=ROOT / path.lstrip("/"))
            if path == "/favorites":
                if route.request.method == "POST":
                    stars.remove(next(s for s in stars if s["page"] == route.request.post_data_json["pages"][0]["page"]))
                return route.fulfill(json=dict(items=stars, revision="1"))
            if path == "/web.gallery_status":
                return route.fulfill(json=state)
            if path == "/web.gallery_related":
                return route.fulfill(json=dict(authors=[], similar=[]))
            if path.startswith("/read/"):
                return route.fulfill(content_type="text/html", body="<p>Reader</p>")
            if path.startswith("/web.page_thumb/"):
                number = int(path.split("/")[-1])
                requests.append(number)
                if number == 679 and requests.count(679) == 1:
                    return route.fulfill(status=503)
            return route.fulfill(content_type="image/svg+xml", body=(
                '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="230"/>'))

        page.route("**/*", serve)
        page.goto("http://gallery.test/book/7")
        page.wait_for_selector(".gh-continuous")
        grid = page.locator("#thumbs-grid")
        pane = page.locator(".comic-pane")
        current = grid.locator("[data-page='680']")
        self.assertEqual(page.locator("#thumbs-nav").count(), 0)
        self.assertIn("806", page.inner_text("#favorite-pages [aria-pressed=true]"))
        self.assertEqual(grid.locator("img[loading=eager]").count(), 8)
        page.evaluate("window.first = document.querySelector('#thumbs-grid img')")
        # A tall pane may have no scroll range until the initial observer
        # fills the viewport. Keep scrolling to the current end as rows arrive.
        page.wait_for_function("""() => {
            const e = document.querySelector('.comic-pane');
            if (document.querySelectorAll('.thumb-col').length > 49) return true;
            e.scrollTop = e.scrollHeight;
            return false;
        }""")
        page.evaluate("""() => {
            const scroll = Element.prototype.scrollIntoView;
            window.moves = [];
            Element.prototype.scrollIntoView = function (options) {
                if (this.matches('.thumb-col')) moves.push(options.behavior);
                scroll.call(this, options);
            };
        }""")
        page.tap(".gh-locate")
        page.wait_for_selector(".gh-retry")
        page.tap(".gh-retry")
        page.wait_for_function("document.querySelector('[data-page=\"679\"] img').naturalWidth > 0")
        self.assertEqual(current.get_attribute("aria-current"), "page")
        self.assertTrue(current.evaluate("a=>a.getBoundingClientRect().top > 0 && a.getBoundingClientRect().bottom < innerHeight"))
        self.assertFalse([n for n in requests if 200 < n < 500])
        self.assertTrue(page.evaluate("window.first === document.querySelector('#thumbs-grid img')"))
        self.assertLess(grid.locator("img").count(), 340)
        located = pane.evaluate("e => e.scrollTop")
        for motion in ("no-preference", "reduce"):
            page.emulate_media(reduced_motion=motion)
            page.evaluate("document.querySelector('.comic-pane').scrollBy(0, 160)")
            page.tap(".gh-locate")
            page.wait_for_function("y => Math.abs(document.querySelector('.comic-pane').scrollTop - y) < 3",
                                   arg=located)
        self.assertEqual(page.evaluate("moves"), ["instant", "smooth", "instant"])

        # Returning from another page preserves browsing, even if progress changed.
        current.tap()
        before = current.bounding_box()["y"]
        state["page"] = 782
        page.tap(".gh-controls a")
        page.wait_for_url("**/read/7/cbz?p=680")
        page.go_back()
        page.wait_for_selector(".gh-continuous")
        page.wait_for_function("y=>Math.abs((document.querySelector('[data-page=\"680\"]')"
                               "?.getBoundingClientRect().top ?? -1) - y) < 3", arg=before)
        page.set_viewport_size(dict(width=390, height=844))
        # Wait for the new column count, not a still-visible row from the tablet.
        page.wait_for_function("""() => getComputedStyle(document.querySelector('#thumbs-grid'))
                               .gridTemplateColumns.split(' ').length === 3""")
        page.wait_for_function("""() => Array.from(document.querySelectorAll('#thumbs-grid a')).some(a => {
            const box = a.getBoundingClientRect();
            return +a.dataset.page > 610 && +a.dataset.page < 710 && box.top >= 0 && box.top < innerHeight;
        })""")
        page.wait_for_function("""() => Array.from(document.querySelectorAll('#thumbs-grid img')).every(img =>
            img.getBoundingClientRect().bottom < 0 || img.getBoundingClientRect().top > innerHeight || img.complete)""")
        pos = pane.evaluate("e=>e.scrollTop")
        group = page.locator("#favorite-pages [role=group] button")
        # Hit the sticky controls at their actual viewport coordinates. A
        # locator tap may scroll the pane toward their original flow position.
        def tap_tab(button):
            page.wait_for_function("""b => {
                const r = b.getBoundingClientRect();
                return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === b;
            }""", arg=button.element_handle())
            box = button.bounding_box()
            page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

        tap_tab(group.last)
        page.wait_for_selector("#thumbs-grid a[href*='favorite=1003']")
        self.assertTrue(grid.locator("a").first.get_attribute("href").endswith("?favorite=1003"))
        pane.evaluate("e=>e.scrollTop=e.scrollHeight")
        page.wait_for_selector("#thumbs-grid [data-page='61']")
        saved_pos = pane.evaluate("e=>e.scrollTop")
        page.evaluate("""() => document.querySelector('[data-page="35"] + .page-star').click()""")
        page.wait_for_function("document.querySelector('#thumbs-grid').galleryPages.favorites.pages.length === 298")
        self.assertFalse(grid.locator("[data-page='35']").count())
        self.assertTrue(grid.locator("[data-page='37']").get_attribute("href").endswith("?favorite=1037"))
        tap_tab(group.first)
        page.wait_for_function("y=>Math.abs(document.querySelector('.comic-pane').scrollTop-y)<3", arg=pos)
        tap_tab(group.last)
        page.wait_for_function("y=>Math.abs(document.querySelector('.comic-pane').scrollTop-y)<3", arg=saved_pos)
        tap_tab(group.first)

        for _ in range(14):
            count = grid.locator(".thumb-col").count()
            if count == 806:
                break
            pane.evaluate("e=>e.scrollTop=e.scrollHeight")
            page.wait_for_function("n=>document.querySelectorAll('.thumb-col').length>n", arg=count)
        pane.evaluate("e=>e.scrollTop=e.scrollHeight")
        page.wait_for_selector("#thumbs-grid [data-page='806']")
        self.assertTrue(page.is_visible(".gh-end"))
        self.assertLess(grid.locator("img").count(), 120)
        grid.locator(".thumb-col").nth(305).focus()
        page.wait_for_function("document.activeElement.dataset.page === '306'")
        self.assertTrue(grid.locator("[data-page='306']").get_attribute("href").endswith("?p=306"))
        pane.evaluate("e=>e.scrollTop=0")
        page.wait_for_function("!document.querySelector('[data-page=\"806\"]')")

        # Fullscreen book navigation destroys the old frame. Back must
        # recover its anchor from the parent entry, not the new book.
        page.goto("http://gallery.test/shelf")
        page.click("[data-comic-gallery]")
        frame = page.frame_locator('iframe[data-view="gallery"]')
        frame.locator(".gh-locate").click()
        anchored = frame.locator("#thumbs-grid [aria-current=page]")
        anchor_y = anchored.bounding_box()["y"]
        frame.locator(".gh-order").evaluate("""nav=>{
            const link=nav.querySelector('[data-hub-book=next]');
            link.href='/book/8';
            setTimeout(() => link.click(), 0);
        }""")
        frame.locator("#thumbs-grid[data-book-id='8']").wait_for()
        page.go_back()
        frame.locator("#thumbs-grid[data-book-id='7']").wait_for()
        self.assertAlmostEqual(anchored.bounding_box()["y"], anchor_y, delta=3)
        for escape in (False, True):
            # Leave without a link activation or an iframe pagehide.
            old_top = frame.locator(".comic-pane").evaluate("e=>e.scrollTop")
            expected = frame.locator(".comic-pane").evaluate("e=>e.scrollTop -= 400")
            self.assertLess(expected, old_top)
            if escape:
                frame.locator("body").press("Escape")
            else:
                page.go_back()
            page.wait_for_url("**/shelf")
            page.go_forward()
            frame.locator(".gh-continuous").wait_for()
            self.assertAlmostEqual(frame.locator(".comic-pane").evaluate("e=>e.scrollTop"), expected, delta=3)

        # No cached archive count. The initial script completes before the
        # count request, and the full short book must appear in one go.
        page.goto("http://gallery.test/short")
        page.wait_for_selector(".gh-continuous")
        self.assertEqual(grid.locator("a").count(), 0)
        counts.pop().fulfill(json={"count": 18})
        page.wait_for_selector("#thumbs-grid [data-page='18']")
        self.assertEqual(grid.locator("a").count(), 18)
        self.assertFalse(page.is_visible(".gh-end"))

        # Retain the first 28 links for reader handoff. After settling, a
        # phone has the next viewport ready without fetching the whole batch.
        state["page"] = 680
        page.set_viewport_size(dict(width=390, height=844))
        # A missing deferred hub must leave native pagination with real sources.
        page.route("**/gallery-hub.js*", lambda route: route.abort())
        page.goto("http://gallery.test/book/7")
        self.assertEqual(page.locator("#thumbs-nav").count(), 1)
        self.assertEqual(grid.locator("img[src]").count(), 28)
        page.unroute("**/gallery-hub.js*")
        requests.clear()
        page.goto("http://gallery.test/book/7")
        page.wait_for_function("document.querySelector('[data-page=\"21\"] img').naturalWidth > 0")
        self.assertEqual(grid.locator("a").count(), 28)
        self.assertEqual(sorted(requests), list(range(1, 22)))
        self.assertFalse(grid.locator("[data-page='9'] img[data-thumbnail]").count())

        # Block six visible tablet requests. Jumping away must free the
        # queue without fetching intermediate rows or waiting for a reply.
        held = []
        page.route("**/web.page_thumb/7/{29,30,31,32,33,34}?w=160*", held.append)
        page.set_viewport_size(dict(width=1024, height=1366))
        page.wait_for_function("document.querySelector('[data-page=\"34\"] img[src]')")
        page.wait_for_function("document.querySelector('[data-page=\"34\"] img').complete === false")
        # Move the blocked row just outside the viewport but still inside the
        # observer margin. It must give up its slots to newly visible images.
        pane.evaluate("""e => {
            const last = e.querySelector('[data-page="34"]').getBoundingClientRect();
            e.scrollTop += last.bottom - e.getBoundingClientRect().top + 2;
        }""")
        page.wait_for_function("document.querySelector('[data-page=\"48\"] img')?.naturalWidth > 0")
        self.assertGreaterEqual(len(held), 6)
        requests.clear()
        page.tap(".gh-locate")
        page.wait_for_function("document.querySelector('[data-page=\"680\"] img')?.naturalWidth > 0")
        self.assertFalse([n for n in requests if 100 < n < 600])
        for route in held:
            route.abort()
        page.unroute_all(behavior="wait")
        self.assertFalse(errors)
