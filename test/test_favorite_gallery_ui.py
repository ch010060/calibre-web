"""Browser tests for the per-account page gallery with invented book records."""
import unittest
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


def gallery_page(items, resume=None):
    def url_for(endpoint, **kwargs):
        return "/static/" + kwargs["filename"] if endpoint == "static" else "/" + endpoint

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=str, get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str,
                       last_modified=str, url_for_other_page=str)
    env.globals.update(url_for=url_for, _=str, csrf_token=lambda: "test", get_flashed_messages=lambda **kw: [])
    user = dict(id=1, is_authenticated=True, is_anonymous=False, locale="zh_Hant_TW", role_upload=lambda: False,
                role_admin=lambda: False, role_viewer=lambda: True, check_visibility=lambda _: True, name="Reader")
    return env.get_template("page_favorites.html").render(
        instance="Calibre-Web", title="Gallery", sidebar=[], page="page_favorites", collection_nav="pages",
        g=dict(user=user, current_theme=1, shelves_access=[], constants=dict(EXTENSIONS_AUDIO=[])),
        payload={"items": items, "resume": resume or {}, "remove": "/remove", "undo": "/undo"}
    )


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class FavoriteGalleryUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_gallery(self, count=6, touch=False, preview=False, phone=False):
        page = self.browser.new_page(viewport={"width": 393 if phone else 834 if touch else 1440, "height": 960},
                                     has_touch=touch or phone, user_agent="Mozilla/5.0 (iPhone)" if phone else None)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        if preview:
            page.add_init_script("""window.FavoritePreview = {
                open: (list, item) => { window.opened = [list.map(x => x.id), item.id]; }
            }""")
        items = [
            dict(id=i, title="Title " + ("10" if i % 2 else "2"), author="Writer " + str(i % 2),
                 book=1 + i % 2, format="cbz", page=count - i + 1, wide=i == 2, unresolved=i == 3,
                 gallery="/book/" + str(1 + i % 2), cover="/cover/1", thumb="/cover/" + str(i),
                 reader="/reader?favorite=" + str(i))
            for i in range(1, count + 1)
        ]
        self.changes = []
        self.resume = {"2:cbz": {"page": 150, "url": "/read/2/cbz?source=favorites"}}
        removed = []

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                return route.fulfill(body=gallery_page(items, self.resume), content_type="text/html")
            if path in ("/remove", "/undo"):
                self.changes.append(route.request.post_data_json)
                if path == "/remove":
                    index = next(i for i, item in enumerate(items) if item["id"] == self.changes[-1]["id"])
                    removed.append(items.pop(index))
                    return route.fulfill(json={"undo": "once"})
                items.append(dict(removed.pop(), id=100))
                return route.fulfill(json={"id": 100})
            if path == "/web.personal_shelves_api":
                return route.fulfill(json=dict(favorite=[], later=[], reading=[], custom=[], page_count=len(items)))
            return serve_library(route, "")

        page.route("**/*", serve)
        page.goto(SITE)
        page.locator("#fg-count:not(:empty)").wait_for()
        return page

    def test_modes_filter_and_preview_order(self):
        page = self.open_gallery(preview=True)
        self.assertEqual(page.locator(".fg-wide").count(), 1)
        self.assertTrue(page.locator(".fg-wide img").evaluate("el => el.clientWidth === el.parentElement.clientWidth"))
        page.locator("#fg-preview").click()
        self.assertEqual(page.evaluate("opened"), [[1, 2, 4, 5, 6], 1])
        page.locator(".fg-missing").wait_for()
        page.locator('[data-view="book"]').click()
        self.assertEqual(page.locator("#fg-results section").count(), 2)
        page.locator(".fg-picture").first.click()
        self.assertEqual(page.evaluate("opened"), [[5, 1, 6, 4, 2], 5])
        page.select_option("#fg-order", "title")
        page.locator("#fg-preview").click()
        self.assertEqual(page.evaluate("opened"), [[6, 4, 2, 5, 1], 6])
        page.fill("#fg-search", "writer 0")
        page.select_option("#fg-orientation", "landscape")
        self.assertEqual(page.locator("#fg-results article").count(), 1)
        self.assertNotIn("writer", page.url)
        page.reload()
        self.assertEqual(page.input_value("#fg-search"), "writer 0")
        self.assertEqual(page.locator("#fg-results article").count(), 1)
        page.fill("#fg-search", "unknown")
        page.locator("#fg-no-match button").click()
        self.assertEqual(page.locator("#fg-results article").count(), 6)

    def test_last_page_removal_and_undo_on_tablet(self):
        page = self.open_gallery(count=49, touch=True)
        self.assertEqual(page.locator("#fg-results article").count(), 48)
        page.locator("#fg-next").tap()
        page.locator(".fg-remove").tap()
        page.locator("#fg-notice button").wait_for()
        self.assertEqual(page.locator("#fg-results article").count(), 48)
        self.assertTrue(page.locator(".fg-pager").is_hidden())
        with page.expect_navigation():
            page.locator("#fg-notice button").tap()
        page.locator("#fg-next").wait_for()
        self.assertEqual(self.changes, [{"id": 49}, {"undo": "once"}])

    def test_tablet_and_phone_layout(self):
        page = self.open_gallery(touch=True)
        self.assertEqual(page.locator(".collection-tabs [aria-current] small").text_content(), "6")
        for width in (1194, 834, 390, 320):
            page.set_viewport_size({"width": width, "height": 1024})
            for mode in ("book", "time"):
                page.locator('[data-view="' + mode + '"]').tap()
                self.assertTrue(page.locator("#favorite-gallery").evaluate("el => el.scrollWidth <= el.clientWidth"))
                self.assertGreaterEqual(page.locator(".fg-remove").first.bounding_box()["width"], 44)
        self.assertEqual(page.locator(".fg-picture").first.get_attribute("href"), "/reader?favorite=1")
        self.assertTrue(page.locator("#fg-preview").is_hidden())

    def test_reader_return_updates_bookmark_without_reloading_thumbnails(self):
        page = self.open_gallery()
        page.locator('[data-view="book"]').click()
        link = page.locator(".fg-resume:visible")
        self.assertEqual(link.text_content(), "繼續第 150 頁")
        self.assertEqual(link.get_attribute("href"), "/read/2/cbz?source=favorites")
        page.evaluate("window.savedThumb = document.querySelector('.fg-picture img')")
        self.resume["2:cbz"]["page"] = 151
        page.evaluate("window.dispatchEvent(new Event('calibre-comic-return'))")
        page.locator('.fg-resume:text("151")').wait_for()
        self.assertTrue(page.evaluate("window.savedThumb === document.querySelector('.fg-picture img')"))
        self.assertEqual(self.changes, [])

    def test_return_from_reader_preserves_group_page_and_scroll(self):
        page = self.open_gallery(count=90)
        page.route("**/reader?*", lambda route: route.fulfill(body="Reader", content_type="text/html"))
        page.locator('[data-view="book"]').click()
        page.locator("#fg-next").click()
        picture = page.locator(".fg-picture").nth(30)
        picture.scroll_into_view_if_needed()
        scroll_y = "el => el.closest('.col-sm-10').scrollTop + window.scrollY"
        before = picture.evaluate(scroll_y)
        self.assertGreater(before, 0)
        picture.click()
        page.go_back()
        self.assertEqual(page.locator(".fg-pager span").text_content(), "2 / 2")
        self.assertTrue(page.locator("#fg-results section").first.is_visible())
        self.assertAlmostEqual(before, picture.evaluate(scroll_y), delta=2)

    def test_empty_state(self):
        page = self.open_gallery(count=0)
        self.assertTrue(page.locator("#fg-first-use").is_visible())
        self.assertTrue(page.locator(".fg-filters").is_hidden())

    def test_continuous_window_and_preferences(self):
        for phone, limit in ((False, 5), (True, 3)):
            with self.subTest(phone=phone):
                page = self.open_gallery(count=336, phone=phone)
                articles = page.locator("#fg-results article")
                self.assertEqual(articles.count(), 48)
                pane = page.locator("#favorite-gallery")
                for number in range(2, 8):
                    pane.evaluate("el => { const p = el.closest('.col-sm-10'); p.scrollTop = p.scrollHeight; }")
                    page.locator('article[data-stream-id="%s"]' % (48 * number)).wait_for(state="attached")
                    self.assertEqual(articles.count(), min(limit, number) * 48)
                pane.evaluate("el => el.closest('.col-sm-10').scrollTop = 0")
                page.locator('article[data-stream-id="%s"]' % ((6 - limit) * 48 + 1)).wait_for(state="attached")
                self.assertEqual(articles.count(), limit * 48)
                page.evaluate("""() => {
                    document.documentElement.dataset.continuous = "0";
                    window.dispatchEvent(new CustomEvent("library-continuous", {detail: false}));
                }""")
                self.assertEqual(articles.count(), 48)
                page.click("#fg-prev")
                self.assertEqual(articles.count(), 48)
                page.close()

    def test_grouped_stream_returns_to_favorite_and_resets_on_filter(self):
        page = self.open_gallery(count=288, touch=True)
        page.route("**/reader?*", lambda route: route.fulfill(body="Reader", content_type="text/html"))
        page.click('[data-view="book"]')
        page.locator("#favorite-gallery").evaluate("""el => {
            const p = el.closest('.col-sm-10');
            p.scrollTop = p.scrollHeight;
        }""")
        target = page.locator('article[data-stream-id="161"] .fg-picture')
        target.evaluate("el => el.scrollIntoView({block: 'center'})")
        page.wait_for_function("location.search.includes('page=2')")
        offset = target.bounding_box()["y"]
        target.click()
        page.go_back()
        target.wait_for()
        self.assertAlmostEqual(target.bounding_box()["y"], offset, delta=2)
        page.fill("#fg-search", "Writer")
        page.select_option("#fg-book", "1")
        self.assertEqual(page.locator(".fg-pager span").text_content(), "1 / 3")
        self.assertEqual(page.locator("#fg-results article").count(), 48)
        self.assertNotIn("Writer", page.url)

    def test_removing_anchor_in_appended_page_keeps_next_favorite_visible(self):
        page = self.open_gallery(count=192, touch=True)
        page.locator("#favorite-gallery").evaluate("""el => {
            const p = el.closest('.col-sm-10');
            p.scrollTop = p.scrollHeight;
        }""")
        page.locator('article[data-stream-id="72"]').evaluate("el => el.scrollIntoView({block: 'center'})")
        page.wait_for_function("location.search.includes('page=2')")
        key, offset = page.locator("#fg-results").evaluate("""grid => {
            const pane = grid.closest('.col-sm-10');
            const line = pane.getBoundingClientRect().top + pane.clientHeight * .3;
            const card = Array.from(grid.children).find(c => c.getBoundingClientRect().bottom > line);
            const y = card.getBoundingClientRect().top;
            card.querySelector('.fg-remove').click();
            return [Number(card.dataset.streamId), y];
        }""")
        page.locator("#fg-notice button").wait_for()
        self.assertEqual(self.changes, [{"id": key}])
        replacement = page.locator('article[data-stream-id="%s"]' % (key + 1))
        self.assertAlmostEqual(replacement.bounding_box()["y"], offset, delta=2)
