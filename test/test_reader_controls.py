"""Tablet, phone and desktop checks on generated CBZ pages and real thumbnail routes."""
import unittest

if __package__:
    from . import test_reader_page_favorites as favorites
else:
    import test_reader_page_favorites as favorites


@unittest.skipUnless(favorites.navigation.sync_playwright, "Browser probes need Playwright")
class ReaderControlsTest(unittest.TestCase):
    fixture = favorites.ReaderPageFavoritesTest
    setUpClass = classmethod(fixture.setUpClass.__func__)
    setUp = fixture.setUp
    open_reader = fixture.open_reader
    wait_page = fixture.wait_page
    tearDown = fixture.tearDown

    def test_picker_uses_named_saved_pages_and_does_not_navigate_until_submit(self):
        self.items["10.png"] = dict(id=2, name="10.png", page=2)
        page = self.open_reader(touch=True, direction=1)
        page.wait_for_load_state("networkidle")
        self.requests.clear()
        page.locator("#reader-jump").tap()
        page.locator("#jump-saved").tap()
        page.wait_for_function("document.querySelector('#jump-tiles img')?.naturalWidth === 160")
        self.assertEqual(page.locator("#jump-tiles button").count(), 1)
        self.assertEqual(page.locator("#jump-number").input_value(), "11")
        self.assertIn("page=3", page.locator("#jump-tiles img").get_attribute("src"))
        page.locator("#jump-all").tap()
        self.assertEqual(page.locator("#jump-tiles button").count(), 2)
        page.locator('[data-block="-1"]').tap()
        self.assertEqual(page.locator("#jump-tiles button").count(), 10)
        page.locator("#jump-number").fill("13")
        self.assertTrue(page.locator("#jump-number + button + button").is_disabled())
        page.keyboard.press("Escape")
        self.assertEqual(page.evaluate("[savedPage, currentImage]"), [0, 0])
        self.assertTrue(all(req.path == "/web.reader_thumbnails" for req in self.requests))
        page.locator("#reader-jump").tap()
        page.locator("#jump-saved").tap()
        page.locator("#sheet-jump [type=submit]").tap()
        self.wait_page(page, 11)
        page.locator("#reader-jump-back").tap()
        self.wait_page(page, 1)
        page.wait_for_load_state("networkidle")
        self.assertEqual(self.bookmarks, [0, 10, 0])
        self.assertFalse(self.writes)

    def test_nested_return_restores_in_page_position(self):
        for mode in (0, 1):
            with self.subTest(mode=mode):
                page = self.open_reader(pageDisplay=mode, fitMode=87)
                page.evaluate("mainContent.scrollTop = 315")
                page.wait_for_function("prevScrollPosition === 315")
                for number in (7, 4):
                    page.locator("#reader-jump").click()
                    page.locator('#jump-tiles button[value="%s"]' % number).click()
                    page.locator("#sheet-jump [type=submit]").click()
                    self.wait_page(page, number)
                page.keyboard.press("Backspace")
                self.wait_page(page, 7)
                page.locator("#reader-jump-back").click()
                self.wait_page(page, 1)
                self.assertAlmostEqual(page.evaluate("mainContent.scrollTop"), 315, delta=1)
                self.assertTrue(page.locator("#reader-jump-back").is_hidden())

    def test_retry_or_resize_during_return_keeps_the_destination_offset(self):
        for retry in (True, False):
            with self.subTest(retry=retry):
                page = self.open_reader(fitMode=87)
                page.evaluate("mainContent.scrollTop = 315")
                page.wait_for_function("prevScrollPosition === 315")
                page.evaluate("readerNavigation.jump(7)")
                self.wait_page(page, 7)
                page.evaluate("""() => {
                    const request = pageQueue.request;
                    pageQueue.request = () => {
                        pageQueue.request = request;
                        document.getElementById('reader-retry').hidden = false;
                    };
                }""")
                page.keyboard.press("Backspace")
                if retry:
                    page.locator("#reader-retry").click()
                else:
                    page.evaluate("window.dispatchEvent(new Event('resize'))")
                self.wait_page(page, 1)
                self.assertAlmostEqual(page.evaluate("mainContent.scrollTop"), 315, delta=1)

    def test_tablet_arrow_turns_a_rotated_page(self):
        page = self.open_reader(touch=True, arrow=1, pageDisplay=2)
        page.evaluate("settings.rotateTimes = 1; updatePage(); toggleReaderControls(true)")
        icon = page.locator("#right svg")
        icon.wait_for()
        icon.tap(timeout=1500)
        self.assertEqual(page.evaluate("currentImage"), 1)

    def test_both_arrows_stay_visible_and_respect_direction(self):
        page = self.open_reader(arrow=1, direction=1)
        page.emulate_media(reduced_motion="reduce")
        page.evaluate("toggleReaderControls(false)")
        for x in (720, 1400, 40):
            page.mouse.move(x, 470)
            for side in ("left", "right"):
                icon = page.locator("#%s svg" % side)
                self.assertTrue(icon.is_visible())
                self.assertGreaterEqual(icon.evaluate("e => Number(getComputedStyle(e).opacity)"), 0.75)
        page.locator("#left").click()
        self.wait_page(page, 2)
        page.keyboard.press("ArrowRight")
        self.wait_page(page, 1)
        page.locator("#left").click()
        self.wait_page(page, 2)
        page.locator("#right").click()
        self.wait_page(page, 1)
        page.evaluate("toggleReaderControls(true)")
        page.locator("#reader-zoom").click()
        self.assertFalse(page.locator("#right").is_visible())
        page.keyboard.press("Escape")
        page.evaluate("settings.arrow = 0; updatePage()")
        self.assertFalse(page.locator("#left").is_visible())
        self.assertFalse(page.locator("#right").is_visible())

    def test_narrow_touch_reader_shows_and_accepts_both_arrows(self):
        page = self.open_reader(touch=True, arrow=1)
        page.set_viewport_size({"width": 393, "height": 852})
        page.evaluate("toggleReaderControls(false)")
        for side, number in (("right", 2), ("left", 1)):
            icon = page.locator("#%s svg" % side)
            self.assertTrue(icon.is_visible())
            icon.tap()
            self.wait_page(page, number)

    def test_toolbar_fit_and_sheet_keyboard_isolation(self):
        page = self.open_reader(touch=True, pageDisplay=2)
        page.evaluate("readerNavigation.jump(2)")
        self.wait_page(page, 2)
        self.assertEqual(page.locator("#reader-jump-back").get_attribute("data-page"), "1")
        for width, height in ((320, 640), (375, 667), (393, 852), (1024, 1366), (1366, 1024), (3840, 2160)):
            page.set_viewport_size({"width": width, "height": height})
            for dense in (False, True):
                with self.subTest(width=width, dense=dense):
                    page.evaluate("d => {readerDevice.update({dense:d}); toggleReaderControls(true)}", dense)
                    if dense and width < 1024:
                        page.locator("#reader-more").tap()
                    self.assertEqual(page.evaluate("""() => {
                        const nodes = document.querySelectorAll('#reader-toolbar button, #reader-actions button, #reader-jump-back, #reader-seek');
                        return Array.from(nodes).filter(node => {
                            const r = node.getBoundingClientRect();
                            if (!r.width) return false;
                            const target = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                            return r.left < 0 || r.right > innerWidth || r.bottom > innerHeight || !node.contains(target);
                        }).map(node => node.outerHTML.slice(0, 90));
                    }"""), [])
                    page.locator("#reader-gestures").tap()
                    page.locator("#sheet-gestures").wait_for()
                    page.keyboard.press("ArrowRight")
                    page.keyboard.press("Backspace")
                    page.keyboard.press("Escape")
                    page.locator("#reader-sheet").wait_for(state="hidden")
                    self.assertEqual(page.evaluate("currentImage"), 1)
                    self.assertTrue(page.locator("#reader-jump-back").is_visible())
