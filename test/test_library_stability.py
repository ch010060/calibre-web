"""Late cover controls, library images and author portraits must not move visible controls."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class LibraryStabilityTest(unittest.TestCase):
    def test_late_controls_and_images(self):
        saved = {"sizes": {"desktop": 112, "tablet": 155, "phone": 112}}
        cases = (("search", 834, saved), ("newest", 900, saved), ("personal-favorite", 1440, saved),
                 ("search", 375, saved), ("author", 960, saved), ("shelf", 1024, saved),
                 ("search", 390, {}), ("discover", 1280, {"layout": {"density": "compact"}}))
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                browser = engine.launch(**({"channel": "chrome"} if engine == pw.chromium else {}))
                try:
                    for section, width, settings in cases:
                        with self.subTest(engine=engine.name, section=section, width=width):
                            self.check_layout(browser, section, width, settings)
                    for timing in ("inline", "frame"):
                        with self.subTest(engine=engine.name, late_padding=timing):
                            self.check_layout(browser, "search", 834, saved, late_padding=timing)
                finally:
                    browser.close()

    def check_layout(self, browser, section, width, settings, late_padding=None):
        html = library_page(section, relevance=section == "search", metadata=True,
                            user_settings={"personal_home": settings})
        if late_padding:
            # At 834px the final gutters change the card size from compact to tiny.
            self.assertIn("showLibraryView();", html)
            restore = 'pane.style.removeProperty("padding");'
            if late_padding == "frame":
                restore = 'requestAnimationFrame(() => pane.style.removeProperty("padding"));'
            html = html.replace("showLibraryView();", f"""
                const pane = document.querySelector(".library-results");
                pane.style.setProperty("padding", "0", "important");
                const layout = document.getElementById("cover-editor").layout;
                const initial = layout.initialGrid;
                layout.initialGrid = grid => {{
                    window.gridWidthBeforeSizing = grid.offsetWidth;
                    initial(grid);
                }};
                showLibraryView();
                {restore}
            """, 1)
        if section == "author":
            # The shared library fixture has no external author data.
            marker = '<div class="discover library-results">'
            html = html.replace(marker, '<section class="author-bio"><img class="author-photo pull-left" '
                                'src="/portrait.svg" alt="Writer">Brief biography</section>' + marker)
        held = {}
        images = []

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/static/js/cover-density.js":
                held["script"] = route
            elif path.startswith("/cover/") or path == "/portrait.svg":
                images.append(route)
            else:
                serve_library(route, html)

        def positions():
            return page.evaluate("""async () => {
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                return ['.library-toolbar', '#library-filter [name=stars]', '#library-filter button',
                        '.author-photo', '.manual-cover-adjust', '#row-grid .book', '#row-list',
                        '#library-end .library-pager'].map(s => {
                    const el = document.querySelector(s);
                    const r = el?.getBoundingClientRect();
                    return r?.width && getComputedStyle(el).visibility === 'visible'
                        ? [r.x, r.y, r.width, r.height] : null;
                });
            }""")

        page = browser.new_page(viewport={"width": width, "height": 1000}, has_touch=width <= 834)
        page.set_default_timeout(5000)
        page.add_init_script("""for (const mode of ["landscape", "portrait"])
            localStorage.setItem("caliBlur.sidebar.1." + mode, "collapsed");""")
        page.route("**/*", serve)
        try:
            with page.expect_request("**/cover-density.js*"):
                page.goto(SITE, wait_until="commit")
            page.wait_for_function("document.readyState === 'interactive' || document.readyState === 'complete'")
            before = positions()
            if late_padding:
                # Measuring the pane must not lay out the cards at a provisional density.
                self.assertEqual(page.evaluate("window.gridWidthBeforeSizing"), 0)
            if section == "author":
                self.assertTrue(page.locator("#row-list").is_visible())
                self.assertFalse(page.locator("#row-grid img[src]").count())
            else:
                self.assertTrue(page.locator("#row-grid .book").first.is_visible())
                self.assertTrue(page.locator("#row-grid").get_attribute("data-cover-size"))
            serve_library(held["script"], html)
            page.wait_for_load_state("domcontentloaded")
            after = positions()
            self.assertEqual(before, after)
            self.assertTrue(images)
            for route in images:
                route.fulfill(content_type="image/svg+xml", body=(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="320"/>'))
            page.wait_for_load_state()
            self.assertEqual(after, positions())
        finally:
            page.close()
