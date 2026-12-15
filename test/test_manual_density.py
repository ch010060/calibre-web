"""Manual shelves retain their own actions and ordering while sharing cover sizes."""
from unittest import TestCase, skipUnless

if __package__:
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    from test_library_controls import SITE, library_page, serve_library, sync_playwright


class ManualDensityTest(TestCase):
    def test_read_only_and_legacy_modes(self):
        discover = library_page(section="discover", metadata=True)
        self.assertIn('class="manual-cover-adjust"', discover)
        self.assertNotIn('id="order_shelf"', discover)
        readonly = library_page(section="shelf", admin=False)
        self.assertIn('class="manual-cover-adjust"', readonly)
        for action in ("delete_shelf", "edit_shelf", "order_shelf", "shelf_down"):
            self.assertNotIn('id="' + action + '"', readonly)
        self.assertNotIn('class="manual-cover-adjust"', library_page(section="shelf", total=0))
        legacy = library_page(section="shelf", theme=0)
        self.assertIn('class="row display-flex"', legacy)
        self.assertNotIn("data-cover-pending", legacy)

    @skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_order_and_list_survive_density_change(self):
        html = library_page(section="shelf", metadata=True, current=1, total=16,
                            user_settings={"personal_home": {"sizes": {"desktop": 138}}})
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.set_default_timeout(4000)
            page.add_init_script("localStorage.setItem('caliBlur.sidebar.1.landscape', 'collapsed')")
            page.route("**/*", lambda route: serve_library(route, html))
            page.goto(SITE)
            trigger = page.locator(".manual-cover-adjust .ph-count")
            trigger.wait_for()
            grid = page.locator("#row-grid")
            before = grid.locator(".book").first.bounding_box()["width"]
            self.assertAlmostEqual(before, 139, delta=2)
            trigger.click()
            page.locator(".ph-range input").press("Home")
            self.assertGreater(grid.locator(".book").first.bounding_box()["width"], before)
            page.locator("#list-button").click()
            trigger.wait_for(state="hidden")
            self.assertTrue(page.locator("#row-list table").is_visible())
            page.locator("#grid-button").click()
            trigger.wait_for()
            self.assertEqual(grid.locator(".book").first.bounding_box()["width"], before)
            self.assertEqual(grid.locator(".title").all_text_contents(), ["Book %d" % n for n in range(16)])
            self.assertTrue(grid.locator(".manual-read").first.is_visible())
            self.assertEqual(page.locator("#order_shelf, #edit_shelf, #delete_shelf, #shelf_down").count(), 4)
            self.assertTrue(page.locator("#new.disabled").count())
            page.locator("#toggle_order_shelf").click()
            self.assertFalse(page.locator("#new.disabled").count())
            browser.close()
