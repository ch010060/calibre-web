"""Exercise spread alignment against the isolated twelve-page Chrome reader."""
import unittest
from unittest.mock import patch

from flask import request

if __package__:
    from . import test_reader_navigation as navigation
    from . import test_reader_toolbar as toolbar
else:
    import test_reader_navigation as navigation
    import test_reader_toolbar as toolbar


@unittest.skipUnless(navigation.sync_playwright, "Browser probes need Playwright")
class ReaderSpreadsTest(unittest.TestCase):
    open_reader = navigation.ReaderNavigationTest.open_reader
    wait_page = navigation.ReaderNavigationTest.wait_page
    tearDown = navigation.ReaderNavigationTest.tearDown
    choose = toolbar.ReaderToolbarTest.choose

    @classmethod
    def setUpClass(cls):
        # Reuse the reversed thumbnail manifest and expose a mock server only
        # to readers that opt in. The other tests cover an anonymous reader.
        fixture = navigation.fixture
        cls.writes = []

        def with_storage(book, bookmarks):
            app = fixture(book, bookmarks)

            @app.context_processor
            def spread_config():
                if "sync" not in request.args:
                    return {}
                rule = cls.writes[-1]["rule"] if cls.writes else None
                revision = f"sample:{len(cls.writes)}"
                return {"spread_config": {"url": "/align", "revision": revision, "rule": rule}}

            @app.post("/align")
            def save_rule():
                data = request.get_json()
                if data["revision"] != f"sample:{len(cls.writes)}":
                    return {"error": "stale"}, 409
                cls.writes.append(data)
                return {"rule": data["rule"], "revision": f"sample:{len(cls.writes)}"}

            return app

        with patch.object(navigation, "fixture", with_storage):
            navigation.ReaderNavigationTest.setUpClass.__func__(cls)

    def setUp(self):
        self.writes.clear()

    def jump(self, page, number):
        page.evaluate("n => readerNavigation.jump(n)", number)
        self.wait_page(page, number)

    def check_spread(self, page, *numbers):
        page.wait_for_function("""expected => {
            const pages = kthoomRenderStats.displayed;
            return pages.length === expected.length && pages.every((n,i) => n + 1 === expected[i]);
        }""", arg=list(numbers))
        self.assertEqual(page.locator("#reader-page").text_content(), "–".join(map(str, numbers)) + " / 12")
        if len(numbers) == 2:
            # Verify physical placement too. A fixed odd/even CSS selector
            # would swap the sides of manually corrected right-to-left pairs.
            self.assertTrue(page.evaluate("""() => {
                const [a, b] = kthoomRenderStats.displayed.map(i => pageSlots[i].getBoundingClientRect());
                return settings.direction ? b.x < a.x : a.x < b.x;
            }"""))

    def test_preview_cancel_and_undo_leave_anchor_and_jump_history_alone(self):
        page = self.open_reader(pageDisplay=2)
        self.jump(page, 6)
        self.check_spread(page, 6, 7)
        page.wait_for_load_state("networkidle")
        self.requests.clear()
        page.locator("#mainContent").focus()
        page.keyboard.press("p")
        dialog = page.locator("#reader-pair-dialog")
        dialog.wait_for()
        self.assertEqual(dialog.locator("button[data-pair-start]").count(), 2)
        dialog.locator('[data-pair-start="2"]').click()
        dialog.locator('[data-pair-start="1"]').click()
        page.keyboard.press("Escape")
        dialog.wait_for(state="hidden")
        self.assertEqual(page.url, self.url)
        self.check_spread(page, 6, 7)
        page.locator("#reader-adjust").click()
        page.locator("#reader-pair-apply").click()
        self.check_spread(page, 5, 6)
        self.assertEqual(page.locator("#reader-seek").input_value(), "6")
        page.locator("#reader-pair-undo").click()
        self.check_spread(page, 6, 7)
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [5, 5])
        self.assertEqual(self.bookmarks, [0, 5])
        self.assertFalse([r for r in self.requests if r.path in ("/web.toggle_read", "/web.set_bookmark")])
        page.locator("#reader-jump-back").click()
        self.wait_page(page, 1)
        self.assertTrue(page.locator("#reader-jump-back").is_hidden())

    def test_preview_without_server_thumbnails(self):
        page = self.open_reader(pageDisplay=2)
        page.evaluate("calibre.readerThumbsUrl = null")
        self.jump(page, 6)
        self.check_spread(page, 6, 7)
        page.keyboard.press("p")
        for selector, count in [("#reader-pair-choices", 4), ("#reader-pair-strip", 6)]:
            page.wait_for_function("""([selector, count]) => {
                const images = Array.from(document.querySelectorAll(selector + " img"));
                return images.length === count && images.every(img => !img.hidden &&
                    img.naturalWidth === 160 && img.src.startsWith("data:image/jpeg") &&
                    img.src === document.querySelector("#thumbnails").children[+img.dataset.index]
                        .querySelector("img").src);
            }""", arg=[selector, count])
            if count == 4:
                page.locator("#reader-pair-local").click()
        page.keyboard.press("Escape")
        page.locator("#reader-pair-dialog").wait_for(state="hidden")
        self.check_spread(page, 6, 7)
        self.assertFalse([r for r in self.requests if r.path == "/web.reader_thumbnails"])

    def test_preview_falls_back_only_for_missing_images(self):
        page = self.open_reader(pageDisplay=2)
        self.jump(page, 6)
        # Page 6 maps to position 8 in the reversed server manifest.
        page.route("**/web.reader_thumbnails?page=8&*", lambda route: route.fulfill(status=404))
        page.keyboard.press("p")
        page.wait_for_function("""() => {
            const images = Array.from(document.querySelectorAll("#reader-pair-choices img"));
            return images.length === 4 && images.every(img => !img.hidden && img.naturalWidth === 160);
        }""")
        images = page.locator("#reader-pair-choices img")
        self.assertEqual(images.evaluate_all("""imgs => imgs.filter(img =>
            img.src.startsWith("data:")).map(img => +img.dataset.index)"""), [5, 5])
        self.check_spread(page, 6, 7)

    def test_local_cut_is_reversible_without_missing_the_previous_singleton(self):
        page = self.open_reader(pageDisplay=2)
        self.jump(page, 6)
        page.locator("#reader-adjust").click()
        page.locator("#reader-pair-local").click()
        page.locator("#reader-pair-apply").click()
        self.check_spread(page, 5, 6)
        self.assertEqual(page.evaluate("currentImage"), 5)
        page.locator("#mainContent").focus()
        for key, expected in (("ArrowLeft", (4,)), ("ArrowLeft", (2, 3)), ("ArrowLeft", (1,)),
                              ("ArrowRight", (2, 3)), ("ArrowRight", (4,)), ("ArrowRight", (5, 6)),
                              ("ArrowRight", (7, 8))):
            page.keyboard.press(key)
            self.check_spread(page, *expected)
        self.jump(page, 12)
        self.check_spread(page, 11, 12)
        page.locator("#setting").click()
        page.locator("#reader-pair-reset").click()
        self.check_spread(page, 12)

    def test_rtl_order_and_mode_switches_preserve_explicit_alignment(self):
        page = self.open_reader(pageDisplay=2, direction=1)
        self.check_spread(page, 1, 2)
        self.jump(page, 5)
        page.locator("#reader-adjust").click()
        page.locator("#reader-pair-apply").click()
        self.check_spread(page, 4, 5)
        self.choose(page, "direction", 0)
        page.locator('#mainContent:not(.manga-spread)').wait_for()
        self.check_spread(page, 4, 5)
        for mode in (0, 1):
            page.locator(f'#reader-toolbar [data-mode="{mode}"]').click()
            self.check_spread(page, 5)
            self.assertTrue(page.locator("#reader-adjust").is_hidden())
            page.locator('#reader-toolbar [data-mode="2"]').click()
            self.check_spread(page, 4, 5)
        self.choose(page, "direction", 1)
        page.locator("#mainContent.manga-spread").wait_for()
        self.check_spread(page, 4, 5)
        self.jump(page, 1)
        self.check_spread(page, 1)
        self.jump(page, 12)
        self.check_spread(page, 12)

    def test_touch_controls_fit_and_cancel_does_not_flip(self):
        page = self.open_reader(pageDisplay=2, touch=True)
        self.jump(page, 6)
        for width, height in ((834, 1194), (1194, 834), (1032, 1376)):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": height})
                page.evaluate("toggleReaderControls(true)")
                trigger = page.locator("#reader-adjust")
                box = trigger.bounding_box()
                self.assertGreaterEqual(min(box["height"], box["width"]), 44)
                trigger.tap()
                for selector in ("#reader-pair-dialog", "#reader-pair-apply", "#reader-pair-local"):
                    box = page.locator(selector).bounding_box()
                    self.assertGreaterEqual(min(box["x"], box["y"]), 0)
                    self.assertLessEqual(box["x"] + box["width"], width)
                    self.assertLessEqual(box["y"] + box["height"], height)
                page.locator("#reader-pair-local").tap()
                page.locator("#reader-pair-cancel").tap()
                page.locator("#reader-pair-dialog").wait_for(state="hidden")
                self.check_spread(page, 6, 7)
                self.assertEqual(page.evaluate("[currentImage, savedPage]"), [5, 5])

    def test_server_rule_loads_in_another_browser_context_and_failed_save_does_not_apply(self):
        self.url += "?sync=1"
        page = self.open_reader(pageDisplay=2)
        self.jump(page, 6)
        page.locator("#reader-adjust").click()
        page.locator("#reader-pair-local").click()
        self.assertEqual(self.writes, [])
        page.locator("#reader-pair-apply").click()
        self.check_spread(page, 5, 6)
        self.assertEqual(self.writes, [{"revision": "sample:0", "rule": {"first": 2, "cuts": [5]}}])

        # open_reader creates a fresh context with no local cache or storage.
        second = self.open_reader(pageDisplay=2, touch=True)
        self.jump(second, 6)
        self.check_spread(second, 5, 6)
        # Reset on the desktop. The tablet's now-stale revision cannot win.
        page.locator("#setting").click()
        page.locator("#reader-pair-reset").click()
        self.check_spread(page, 6, 7)
        self.assertEqual(self.writes[-1], {"revision": "sample:1", "rule": None})
        second.locator("#reader-adjust").tap()
        with second.expect_response("**/align") as response:
            second.locator("#reader-pair-apply").tap()
        self.assertEqual(response.value.status, 409)
        second.wait_for_load_state("networkidle")
        self.check_spread(second, 5, 6)
        self.assertEqual(len(self.writes), 2)
