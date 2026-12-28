"""The actual detail template, original grid, and two reading-source transitions."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_gallery_toolbar import ROOT, book_page, sync_playwright
else:
    from test_gallery_toolbar import ROOT, book_page, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class GalleryHubTest(unittest.TestCase):
    def test_gallery(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                with self.subTest(engine=engine.name):
                    browser = engine.launch(**({"channel": "chrome"} if engine.name == "chromium" else {}))
                    try:
                        self.exercise(browser)
                    finally:
                        browser.close()

    def exercise(self, browser):
        page = browser.new_page(has_touch=True)
        page.set_default_timeout(5000)
        errors, reads, stars = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        state = dict(status="reading", page=31, total=32, when="2026-01-01T00:00:00Z")
        scripts = '<script src="/static/js/reading-source.js" data-account="1"></script>'
        html = book_page(["cbz"], thumbnails=True, hub=state, title="Summer",
                         languages=[dict(lang_code="zho", language_name="中文"), dict(lang_code="jpn", language_name="日文")],
                         series=[dict(id=12, name="Coast")])
        html = html.replace("<body", '<meta name="personal-shelves-url" data-csrf="test"><body')
        related = dict(title="Winter", id=9, url="/book/9", status="new", cover="/web.get_cover")
        author_id = 2

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                return route.fulfill(content_type="text/html", body=scripts +
                                     '<div data-reading-order="7,8" data-source-label="Shelf">'
                                     '<a data-comic-gallery href="/book/7">A</a></div>')
            if path.startswith("/book/"):
                book = html.replace('data-book-id="7"', f'data-book-id="{path.split("/")[-1]}"')
                return route.fulfill(content_type="text/html", body=book + scripts)
            if path.startswith("/static/"):
                return route.fulfill(path=ROOT / path.lstrip("/"))
            if path == "/web.gallery_status":
                return route.fulfill(json=state)
            if path == "/web.gallery_related":
                return route.fulfill(json=dict(authors=[dict(id=author_id, name="Writer", count=2, books=[related])], similar=[]))
            if path == "/web.reader_next":
                return route.fulfill(json=dict(items=[dict(id=i, title=str(i), gallery=f"/book/{i}",
                                                           cover="/web.get_cover") for i in [7, 8]]))
            if path == "/favorites":
                if route.request.method == "POST":
                    data = route.request.post_data_json
                    stars[:] = [dict(id=23, page=data["pages"][0]["page"], name="x")] if data["active"] else []
                return route.fulfill(json=dict(items=stars, revision="1"))
            if path.startswith("/read/"):
                reads.append(route.request.url)
                return route.fulfill(content_type="text/html", body=scripts + "<p>Reader</p>")
            if path.startswith("/web.page_thumb") or path in ("/web.get_cover", "/web.creator_portrait"):
                return route.fulfill(content_type="image/svg+xml", body=(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="460"/>'))
            return route.fulfill(status=204)

        page.route("**/*", serve)
        page.goto("http://gallery.test/")
        page.click("a")
        page.wait_for_selector(".gh-active")
        self.assertEqual(page.inner_text(".gh-buttons .gh-primary"), "繼續第 31 頁")
        self.assertEqual(page.get_attribute(".gh-restart", "href"), "/read/7/cbz?p=1")
        self.assertEqual(page.inner_text(".gh-back"), "‹ Shelf")
        page.click(".gh-list")
        self.assertEqual(page.inner_text(".gh-queue [aria-current] span"), "7")
        page.keyboard.press("Escape")
        for width, height, columns in [(1440, 900, 7), (1024, 1366, 7), (390, 844, 3), (320, 680, 3)]:
            page.set_viewport_size(dict(width=width, height=height))
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            page.wait_for_function("n => getComputedStyle(document.querySelector('#thumbs-grid'))"
                                   ".gridTemplateColumns.split(' ').length === n", arg=columns)
            self.assertLessEqual(page.locator("#gallery-hub").evaluate("e=>e.scrollWidth-e.clientWidth"), 1)
            actions = page.locator(".gh-buttons").bounding_box()
            for selector in (".gh-primary", ".gallery-download", ".gh-menu"):
                button = page.locator(selector).bounding_box()
                self.assertAlmostEqual(button["y"], actions["y"], delta=1)
                self.assertGreaterEqual(button["height"], 44)
            self.assertFalse(page.is_visible("#edit_book"))
            page.tap(".gh-menu")
            for button in ("#add-to-shelf", "#have_read_cb", ".gh-restart", "#edit_book", "#archived_cb"):
                self.assertTrue(page.is_visible(button), button)
            page.keyboard.press("Escape")
            self.assertTrue(page.locator(".gh-menu").evaluate("e => document.activeElement === e"))
            tags = page.locator("#gallery-tags").bounding_box()
            cover = page.locator("#detailcover").bounding_box()
            badges = page.locator(".gh-line").bounding_box()
            title = page.locator("#title").bounding_box()
            self.assertGreaterEqual(badges["x"], cover["x"] + cover["width"])
            self.assertAlmostEqual(tags["x"], actions["x"], delta=1)
            self.assertAlmostEqual(tags["width"], actions["width"], delta=1)
            self.assertLessEqual(tags["y"] - actions["y"] - actions["height"], 12)
            if width >= 1024:
                self.assertGreater(badges["y"], title["y"])
                self.assertAlmostEqual(title["y"], cover["y"], delta=1)
                self.assertAlmostEqual(actions["x"], title["x"], delta=1)
            else:
                self.assertLess(badges["y"], title["y"])
                self.assertAlmostEqual(actions["x"], cover["x"], delta=1)
        self.assertEqual(page.locator(".gh-options, #gallery-more, .gallery-facts:visible").count(), 0)
        self.assertEqual(page.locator(".gh-badge").all_inner_texts(), ["中文", "日文", "CBZ"])
        self.assertEqual(page.inner_text(".gh-series a"), "Coast")
        self.assertIn("第 3 卷", page.inner_text(".gh-series"))
        self.assertEqual(page.inner_text(".gh-publisher a"), "Publisher")
        self.assertEqual(page.inner_text(".gh-author a"), "Writer")
        page.tap(".gh-locate")
        page.tap("#thumbs-grid a[aria-current=page]")
        self.assertGreater(page.locator(".gh-preview").bounding_box()["width"], 195)
        page.keyboard.press("ArrowLeft")
        page.tap(".gh-controls [aria-pressed=false]")
        page.wait_for_selector(".gh-controls [aria-pressed=true]")
        self.assertTrue(page.get_attribute(".gh-controls a", "href").endswith("?favorite=23"))
        page.keyboard.press("Escape")
        page.tap("#favorite-pages [role=group] button:last-child")
        self.assertEqual(page.get_attribute("#thumbs-grid a", "data-page"), "30")
        page.tap(".gh-more")
        self.assertEqual(page.get_attribute(".gh-dialog h3 a", "href"), "http://gallery.test/web.books_list/2")
        self.assertEqual(page.inner_text(".gh-dialog .gh-cards span"), "Winter")
        page.keyboard.press("Escape")
        self.assertFalse(reads)
        state.update(status="done", page=1)
        page.evaluate("window.dispatchEvent(new Event('calibre-comic-return'))")
        page.wait_for_selector('.gh-buttons a[href$="source=collection"]')
        self.assertEqual(page.inner_text(".gh-status b"), "100%")
        page.tap(".gh-order a[data-hub-book=next]")
        page.wait_for_url("**/book/8")
        self.assertEqual(page.evaluate("window.CalibreReadingSource.current(8).index"), 1)
        scripts += ('<link rel="stylesheet" href="/static/css/comic-immersive.css">'
                    '<script defer src="/static/js/comic-immersive.js" data-auto="1" data-account="1"></script>')
        page.goto("http://gallery.test/")
        page.tap("a")
        gallery = page.frame_locator('iframe[data-view="gallery"]')
        gallery.locator(".gh-order a[data-hub-book=next]").tap()
        page.wait_for_url("**/book/8")
        gallery.locator(".gh-order a[data-hub-book=previous]").wait_for()
        page.go_back()
        page.wait_for_url("**/book/7")
        # The server-rendered links exist before the new iframe has finished
        # binding preview and immersive navigation after history traversal.
        gallery.locator(".gh-continuous .gh-order a[data-hub-book=next]").wait_for()
        # Wait for the parent to bind the replacement iframe. Check both hit
        # targets in their own viewport before tapping through the outer page.
        first = gallery.locator(".comic-embedded #thumbs-grid a[data-page='1']")
        point = first.evaluate("""async link => {
            link.scrollIntoView({block: 'center', behavior: 'instant'});
            await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
            const box = link.getBoundingClientRect();
            const frame = window.frameElement.getBoundingClientRect();
            const x = box.left + box.width / 2, y = box.top + box.height / 2;
            return {x: frame.left + x, y: frame.top + y,
                hit: document.elementFromPoint(x, y)?.closest('a')?.dataset.page,
                outer: parent.document.elementFromPoint(frame.left + x, frame.top + y)?.dataset.view};
        }""")
        self.assertEqual((point.get("hit"), point.get("outer")), ("1", "gallery"), point)
        page.touchscreen.tap(point["x"], point["y"])
        self.assertTrue(gallery.locator(".gh-controls a").get_attribute("href").endswith("?p=1"))
        gallery.locator(".gh-controls a").tap()
        reader = page.frame_locator('iframe[data-view="reader"]')
        reader.locator("p").wait_for()
        self.assertEqual(reader.locator("body").evaluate(
            "e => e.ownerDocument.defaultView.CalibreReadingSource.current(7).ids"), [7, 8])
        page.go_back()
        gallery.locator(".gh-back").tap()
        page.wait_for_url("http://gallery.test/")
        author_id = "a2"
        html = book_page(["cbz"], thumbnails=True, hub=state, title="Summer",
                         creator_rows=[("a1", "Writer", "portrait"), ("a2", "KA編集部", "")])
        page.goto("http://gallery.test/book/7")
        page.wait_for_selector(".gh-active")
        self.assertEqual(page.locator(".gh-author svg text").text_content(), "KA")
        page.tap(".gh-more")
        self.assertEqual(page.get_attribute(".gh-dialog h3 a", "href"), "http://gallery.test/creators?who=a2")
        page.keyboard.press("Escape")
        for width in (1440, 1024, 390, 320):
            page.set_viewport_size(dict(width=width, height=900))
            for selector in (".gh-author img", ".gh-author svg"):
                bounds = page.locator(selector).bounding_box()
                self.assertEqual((bounds["width"], bounds["height"]), (28, 28))
        self.assertEqual(errors, [])
