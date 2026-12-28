"""WebKit resize regression on the ranked search page with synthetic metadata."""
import unittest
from pathlib import Path

if __package__:
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class WebKitSearchTest(unittest.TestCase):
    def test_mobile_search_fits_visible_area_after_focus_and_pan(self):
        with sync_playwright() as pw:
            if not Path(pw.webkit.executable_path).exists():
                self.skipTest("Install Playwright WebKit for this regression")
            browser = pw.webkit.launch(headless=True)
            page = browser.new_page(viewport=dict(width=393, height=852), is_mobile=True, has_touch=True)
            page.set_default_timeout(5000)
            html = library_page()
            page.route("**/*", lambda r: serve_library(r, html))
            items = [dict(id=i, query="Moon", mode="advanced", count=1) for i in range(1, 6)]
            page.route("**/search.recent_searches", lambda r: r.fulfill(
                json=dict(items=items, enabled=True, previews=True)))
            creator = dict(name="月光社", kind="社團", href="/creators", portrait="/cover/1", count=3)
            page.route("**/ajax/suggest?*", lambda r: r.fulfill(json=dict(
                groups=dict(creators=[creator]), suggestions=[])))
            page.goto(SITE)
            field = page.locator("#query")
            field.tap()
            page.locator(".sh-settings").wait_for()
            self.assertGreaterEqual(field.evaluate("e => parseFloat(getComputedStyle(e).fontSize)"), 16)

            # Mobile emulation has no software keyboard or automatic focus zoom.
            def check_panel(event, left, width):
                page.evaluate("""([event, offsetLeft, width]) => {
                    for (const [key, value] of Object.entries({offsetLeft, width, height: 300})) {
                        Object.defineProperty(visualViewport, key, {value, configurable: true});
                    }
                    visualViewport.dispatchEvent(new Event(event));
                }""", [event, left, width])
                panel = page.locator("#search-suggest")
                box = panel.bounding_box()
                self.assertAlmostEqual(box["x"], left + 8, delta=0.5)
                self.assertAlmostEqual(box["width"], width - 16, delta=0.5)
                self.assertLessEqual(box["y"] + box["height"], 300)
                self.assertTrue(panel.evaluate("p => p.scrollWidth <= p.clientWidth"))

            check_panel("resize", 25, 343.5)
            field.fill("月光")
            page.locator(".sh-creator").wait_for()
            check_panel("scroll", 10, 343.5)
            check_panel("resize", 0, 393)
            browser.close()

    def test_ranked_grid_and_sticky_toolbar_settle_after_resizing(self):
        with sync_playwright() as pw:
            if not Path(pw.webkit.executable_path).exists():
                self.skipTest("Install Playwright WebKit for this regression")
            browser = pw.webkit.launch(headless=True)
            page = browser.new_page(viewport=dict(width=1440, height=900))
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            html = library_page(section="search", relevance=True, metadata=True, current=1)
            page.route("**/*", lambda route: serve_library(route, html))
            page.goto(SITE)
            for width in (1440, 1090, 834, 1280, 1024, 1440):
                page.set_viewport_size(dict(width=width, height=900))
                page.wait_for_function("""w => {
                    const tools = document.querySelector('.library-toolbar');
                    const css = getComputedStyle(tools);
                    const height = css.position === 'sticky' ? tools.offsetHeight : 0;
                    const grid = document.querySelector('#row-grid');
                    return innerWidth === w && grid.offsetWidth > 0 &&
                        css.getPropertyValue('--library-tools-height').trim() === height + 'px';
                }""", arg=width)
                page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            self.assertEqual(errors, [])
            browser.close()
