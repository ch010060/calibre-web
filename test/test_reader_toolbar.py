"""Chrome regressions for the immersive comic toolbar, using the navigation fixture."""
import unittest

if __package__:
    from . import test_reader_navigation as navigation
else:
    import test_reader_navigation as navigation


@unittest.skipUnless(navigation.sync_playwright, "Browser probes need Playwright")
class ReaderToolbarTest(unittest.TestCase):
    # Share the isolated CBZ server and browser helpers without inheriting and
    # running all of the navigation suite's test methods a second time.
    setUpClass = classmethod(navigation.ReaderNavigationTest.setUpClass.__func__)
    open_reader = navigation.ReaderNavigationTest.open_reader
    wait_page = navigation.ReaderNavigationTest.wait_page
    wait_thumbnails = navigation.ReaderNavigationTest.wait_thumbnails
    seek_point = navigation.ReaderNavigationTest.seek_point
    tearDown = navigation.ReaderNavigationTest.tearDown

    def choose(self, page, name, value):
        button = page.locator(f'#reader-toolbar [data-menu="{name}"]')
        button.click()
        self.assertEqual(button.get_attribute("aria-expanded"), "true")
        page.locator(f'#reader-menu [data-value="{value}"]').click()
        page.locator("#reader-menu").wait_for(state="hidden")
        self.assertEqual(button.get_attribute("aria-expanded"), "false")
        self.assertTrue(page.locator(f'#settings input[name="{name}"][value="{value}"]').is_checked())
        self.assertEqual(page.evaluate("key => JSON.parse(localStorage.kthoomSettings)[key]", name), value)

    def test_modes_share_settings_and_keep_the_current_page_and_jump_history(self):
        page = self.open_reader()
        page.locator("#reader-page").click()
        page.locator("#reader-page-input").fill("4")
        page.keyboard.press("Enter")
        self.wait_page(page, 4)
        for mode, selector in ((2, ".two-pages"), (1, ".long-strip"), (0, ":not(.two-pages):not(.long-strip)")):
            button = page.locator(f'#reader-toolbar [data-mode="{mode}"]')
            button.click()
            page.locator("#mainContent" + selector).wait_for()
            self.assertEqual(button.get_attribute("aria-pressed"), "true")
            self.assertEqual(page.locator('#reader-toolbar [data-mode][aria-pressed="true"]').count(), 1)
            self.assertTrue(page.locator(f'#settings input[name="pageDisplay"][value="{mode}"]').is_checked())
            self.assertEqual(page.evaluate("[currentImage, savedPage]"), [3, 3])
        page.locator("#reader-jump-back").click()
        self.wait_page(page, 1)
        self.assertTrue(page.locator("#reader-jump-back").is_hidden())

    def test_settings_and_shortcuts_update_toolbar_in_both_directions(self):
        page = self.open_reader()
        page.locator("#setting").click()
        page.locator("#twoPages").check()
        page.locator("#settings-modal .closer").click()
        page.locator('#reader-toolbar [data-mode="2"][aria-pressed="true"]').wait_for()
        page.locator("#mainContent").focus()
        page.keyboard.press("s")
        page.locator('#reader-toolbar [data-mode="0"][aria-pressed="true"]').wait_for()
        self.choose(page, "fitMode", 87)
        self.choose(page, "rotateTimes", 1)
        page.wait_for_function("pageSlots[0].__kthoomRender?.rotateTimes === 1")
        page.locator("#mainContent").focus()
        page.keyboard.press("l")
        page.keyboard.press("h")
        self.assertTrue(page.locator("#r0").is_checked())
        self.assertTrue(page.locator("#fitHeight").is_checked())
        self.assertEqual(page.evaluate("[settings.rotateTimes, settings.fitMode, currentImage]"), [0, 72, 0])

    def test_direction_changes_update_existing_seek_and_spread_controls(self):
        page = self.open_reader(pageDisplay=2)
        self.choose(page, "direction", 1)
        page.locator('#reader-timeline[dir="rtl"]').wait_for()
        page.mouse.click(*self.seek_point(page, 1 - 6 / 11))
        self.wait_page(page, 7)
        self.assertEqual(page.evaluate("kthoomRenderStats.displayed"), [6, 7])
        page.locator("#reader-jump-back").click()
        self.wait_page(page, 1)
        self.assertEqual(page.evaluate("kthoomRenderStats.displayed"), [0, 1])

    def test_menu_holds_immersive_controls_and_escape_only_closes_the_menu(self):
        page = self.open_reader(autoFullscreen=1)
        before = page.locator("#mainContent").bounding_box()
        page.locator('#reader-toolbar [data-menu="fitMode"]').click()
        page.mouse.move(920, 380)
        # Exceed the normal 2.4 s timeout without moving over the controls.
        page.wait_for_timeout(2650)
        self.assertTrue(page.locator("#titlebar.controls-visible").count())
        self.assertTrue(page.locator("#reader-menu").is_visible())
        page.keyboard.press("Escape")
        page.locator("#reader-menu").wait_for(state="hidden")
        self.assertEqual(page.url, self.url)
        self.assertEqual(page.locator("#mainContent").bounding_box(), before)
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])

    def test_keyboard_menu_and_desktop_contents_keep_the_page(self):
        page = self.open_reader()
        trigger = page.locator('#reader-toolbar [data-menu="fitMode"]')
        trigger.focus()
        page.keyboard.press("Enter")
        page.keyboard.press("End")
        self.assertEqual(page.evaluate("document.activeElement.dataset.value"), "78")
        page.keyboard.press("Enter")
        self.assertTrue(page.locator("#fitNative").is_checked())
        self.assertTrue(trigger.evaluate("el => document.activeElement === el"))
        page.keyboard.press("Enter")
        page.keyboard.press("w")
        self.assertTrue(page.locator("#fitWidth").is_checked())
        self.assertTrue(page.locator("#reader-menu").is_hidden())
        page.locator("#reader-contents").click()
        page.locator("#sidebar.open").wait_for()
        page.locator("#slider").click()
        page.locator("#sidebar.open").wait_for(state="detached")
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])

    def test_tab_still_reaches_toolbar_after_desktop_contents_is_hidden(self):
        page = self.open_reader()
        page.add_init_script("delete HTMLElement.prototype.focusGroup")
        page.reload()
        self.wait_page(page, 1)
        page.locator("#reader-contents").focus()
        self.assertEqual(page.locator('#reader-toolbar [tabindex="0"]').get_attribute("id"), "reader-contents")
        page.set_viewport_size({"width": 720, "height": 960})
        page.locator("#reader-contents").wait_for(state="hidden")
        page.locator("#reader-seek").focus()
        page.keyboard.press("Tab")
        self.assertTrue(page.evaluate("document.activeElement.matches('#reader-toolbar [data-mode]')"))
        self.assertEqual(page.locator('#reader-toolbar [tabindex="0"]').count(), 1)

    def test_tablet_groups_fit_and_outside_tap_only_dismisses(self):
        page = self.open_reader(touch=True)
        for w, h in ((834, 1194), (1194, 834), (1032, 1376)):
            with self.subTest(viewport=(w, h)):
                page.set_viewport_size({"width": w, "height": h})
                page.evaluate("toggleReaderControls(true)")
                buttons = page.locator("#reader-toolbar [data-mode], #reader-toolbar [data-menu]")
                boxes = buttons.evaluate_all("""buttons => buttons.map(b => {
                    const r = b.getBoundingClientRect();
                    return [!!b.dataset.mode, r.left, r.right, r.width, r.height];
                })""")
                self.assertEqual(len(boxes), 6)
                for mode, left, right, width, height in boxes:
                    self.assertGreaterEqual(min(width, height), 44)
                    self.assertGreaterEqual(left, 0)
                    self.assertLessEqual(right, w)
                    if mode:
                        self.assertLessEqual(right, w / 2)
                    else:
                        self.assertGreaterEqual(left, w / 2)
                page.locator('#reader-toolbar [data-menu="rotateTimes"]').tap()
                menu = page.locator("#reader-menu")
                box = menu.bounding_box()
                self.assertGreaterEqual(min(box["x"], box["y"]), 0)
                self.assertLessEqual(box["x"] + box["width"], w)
                self.assertLessEqual(box["y"] + box["height"], h)
                page.touchscreen.tap(w * .76, h * .27)
                menu.wait_for(state="hidden")
                self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])
        page.wait_for_load_state("networkidle")
        self.assertEqual(self.bookmarks, [0])

    def test_drag_hides_shortcuts_without_moving_slider_or_flipping(self):
        page = self.open_reader()
        before = page.locator("#reader-seek").bounding_box()
        page.mouse.move(*self.seek_point(page, .15))
        page.mouse.down()
        page.mouse.move(*self.seek_point(page, 7 / 11))
        self.wait_thumbnails(page, 7)
        page.wait_for_function("""() => {
            const toolbar = document.getElementById('reader-toolbar');
            const style = getComputedStyle(toolbar);
            return !toolbar.offsetHeight || style.visibility === 'hidden' || style.opacity === '0';
        }""")
        self.assertEqual(page.locator("#reader-seek").bounding_box(), before)
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])
        page.mouse.up()
        self.wait_page(page, 8)
        page.locator('#reader-toolbar [data-mode="2"]').click()
        page.locator("#mainContent.two-pages").wait_for()
        self.assertEqual(page.evaluate("currentImage"), 7)
