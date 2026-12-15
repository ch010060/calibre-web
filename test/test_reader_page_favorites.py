"""Exercise the reader's saved pages against a synthetic archive and a reversed server index."""
import unittest
from unittest.mock import patch

from flask import request

if __package__:
    from . import test_reader_navigation as navigation
else:
    import test_reader_navigation as navigation


@unittest.skipUnless(navigation.sync_playwright, "Browser probes need Playwright")
class ReaderPageFavoritesTest(unittest.TestCase):
    open_reader = navigation.ReaderNavigationTest.open_reader
    wait_page = navigation.ReaderNavigationTest.wait_page
    tearDown = navigation.ReaderNavigationTest.tearDown

    @classmethod
    def setUpClass(cls):
        fixture = navigation.fixture
        cls.writes = []
        cls.items = {}

        def with_storage(book, bookmarks):
            app = fixture(book, bookmarks)

            @app.context_processor
            def favorites_config():
                return {"page_favorites_config": {"url": "/favorites", "revision": "test"}}

            @app.route("/favorites", methods=["GET", "POST"])
            def favorites():
                if request.method == "POST":
                    data = request.get_json()
                    cls.writes.append(data)
                    for item in data["pages"]:
                        name = item["name"]
                        if data["active"]:
                            cls.items[name] = dict(id=item["page"], name=name, page=13 - item["page"])
                        else:
                            cls.items.pop(name, None)
                return {"items": list(cls.items.values()), "revision": "test", "unresolved": []}
            return app

        with patch.object(navigation, "fixture", with_storage):
            navigation.ReaderNavigationTest.setUpClass.__func__(cls)

    def setUp(self):
        self.items.clear()
        self.writes.clear()
        self.errors = []
        self.bookmarks.clear()

    def test_single_toggle_mark_preview_and_undo(self):
        page = self.open_reader()
        page.locator("#reader-favorite:enabled").wait_for()
        page.keyboard.press("m")
        page.locator("#reader-favorite[aria-pressed=true]").wait_for()
        self.assertEqual(self.writes, [dict(active=True, revision="test", pages=[dict(name="00.png", page=1)])])
        self.assertEqual(page.locator(".favorite-mark").count(), 1)
        page.locator("#reader-page").click()
        page.locator('#reader-filmstrip .favorite[data-tile="1"]').wait_for()
        page.keyboard.press("Escape")
        page.locator("#reader-favorite").click()
        page.locator("#reader-favorite[aria-pressed=false]").wait_for()
        self.assertFalse(self.items)
        page.locator("#reader-favorite-notice button").click()
        page.locator("#reader-favorite[aria-pressed=true]").wait_for()
        self.assertEqual(self.bookmarks, [0])

    def test_rtl_pair_and_partial_save_undo(self):
        self.items["00.png"] = dict(id=1, name="00.png", page=12)
        page = self.open_reader(pageDisplay=2, direction=1)
        page.locator("#reader-favorite[aria-pressed=mixed]").click()
        pair = page.locator("#reader-favorite-pair button")
        self.assertEqual(pair.evaluate_all("buttons => buttons.map(b => b.dataset.page)"), ["2", "1"])
        page.keyboard.press("Escape")
        page.locator("#reader-favorite-dialog").wait_for(state="hidden")
        self.assertFalse(self.writes)
        page.keyboard.press("m")
        page.locator("#reader-favorite-both").click()
        page.locator("#reader-favorite[aria-pressed=true]").wait_for()
        self.assertEqual(self.writes[0]["pages"], [dict(name="01.png", page=2)])
        page.locator("#reader-favorite-notice button").click()
        page.locator("#reader-favorite[aria-pressed=mixed]").wait_for()
        self.assertEqual(list(self.items), ["00.png"])

    def test_tablet_strip_saves_current_page(self):
        page = self.open_reader(touch=True, pageDisplay=1)
        page.evaluate("readerNavigation.jump(6)")
        self.wait_page(page, 6)
        page.locator("#reader-favorite").tap()
        page.locator("#reader-favorite[aria-pressed=true]").wait_for()
        self.assertEqual(self.writes[0]["pages"], [dict(name="05.png", page=6)])

    def test_touch_pair_and_small_screen_toolbar(self):
        page = self.open_reader(touch=True, pageDisplay=2)
        page.evaluate("readerNavigation.jump(6)")
        self.wait_page(page, 6)
        for width in (834, 390, 320):
            page.set_viewport_size({"width": width, "height": 936})
            self.assertTrue(page.locator("#reader-favorite").evaluate("""button => {
                const box = button.getBoundingClientRect();
                return box.left >= 0 && box.right <= innerWidth && box.height >= 44;
            }"""))
        page.locator("#reader-favorite").tap()
        page.locator("#reader-favorite-both").tap()
        page.locator("#reader-favorite[aria-pressed=true]").wait_for()
        self.assertEqual(self.writes[0]["pages"], [dict(name="05.png", page=6), dict(name="06.png", page=7)])

    def visit_favorite(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.goto(self.url + "?favorite=7")
        return page

    def test_open_saved_member_ignores_server_ordinal(self):
        self.items["06.png"] = dict(id=7, name="06.png", page=6)
        page = self.visit_favorite()
        self.wait_page(page, 7)
        page.wait_for_load_state("networkidle")
        self.assertEqual(self.bookmarks, [6])

    def test_missing_member_never_bookmarks_fallback_page(self):
        self.items["missing.png"] = dict(id=7, name="missing.png", page=6)
        page = self.visit_favorite()
        page.locator("#reader-retry").wait_for()
        page.route("**/web.show_book", lambda route: route.fulfill(body="Gallery", content_type="text/html"))
        page.keyboard.press("Escape")
        page.wait_for_url(self.url + "web.show_book")
        self.assertFalse(self.bookmarks)
