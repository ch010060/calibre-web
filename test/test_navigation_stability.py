"""The shell must be in its final position even before footer scripts arrive."""
import unittest

if __package__:
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class NavigationStabilityTest(unittest.TestCase):
    def test_no_shift_when_navigation_and_shelf_counts_load(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                options = dict(channel="chrome") if engine == pw.chromium else {}
                with engine.launch(**options) as browser:
                    for width, height, touch in ((1440, 900, False), (1200, 1500, False),
                                                 (834, 1194, True), (1194, 834, True),
                                                 (390, 844, True), (1024, 900, False)):
                        with self.subTest(engine=engine.name, width=width):
                            self.check_layout(browser, width, height, touch)

    def check_layout(self, browser, width, height, touch):
        page = browser.new_page(viewport=dict(width=width, height=height), has_touch=touch)
        page.set_default_timeout(3500)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("""
            localStorage.setItem("caliBlur.sidebar.1.landscape", "collapsed");
            localStorage.setItem("caliBlur.sidebar.2.portrait", "collapsed");
            localStorage.setItem("caliBlur.groups.1.more", "open");
        """)
        html = library_page()
        pending = []

        def serve(route):
            if route.request.url.endswith("/jquery.min.js"):
                pending.append(route)
            else:
                serve_library(route, html)

        def boxes():
            return page.evaluate("""() => {
                const rects = {};
                for (const selector of ["#gallery-navigation-toggle", ".home-btn", ".plexBack",
                    "#query", "#advanced_search", ".profileDrop", "#top_admin", "#top_tasks",
                    "body > .container-fluid > .row-fluid > .col-sm-10", "#nav_history", "#nav_recent",
                    "[data-group=browse] > summary"]) {
                    const box = document.querySelector(selector)?.getBoundingClientRect();
                    if (box?.width && box.right > 0 && box.left < innerWidth) {
                        rects[selector] = [box.x, box.y, box.width, box.height];
                    }
                }
                return rects;
            }""")

        page.route("**/*", serve)
        try:
            page.goto(SITE, wait_until="commit")
            page.wait_for_selector("script[src$='/jquery.min.js']", state="attached")
            before = boxes()
            self.assertIn(".home-btn", before)
            self.assertEqual("#nav_history" in before, width == 1200)
            serve_library(pending.pop(), html)
            page.wait_for_load_state()
            self.assertEqual(boxes(), before)
            if touch:
                if width >= 768:
                    page.locator("#gallery-navigation-toggle").tap()
                    page.wait_for_selector("dialog[open] #scnd-nav")
                else:
                    page.locator(".navbar-toggle").tap()
                    page.wait_for_selector(".navbar-collapse.in #scnd-nav")
                    page.evaluate("""() => Promise.all(document.querySelector(".navbar-collapse")
                        .getAnimations().map(animation => animation.finished))""")
                # A slow first shelf response must not push a visible drawer item away.
                before = boxes()
                self.assertIn("#nav_history", before)
            page.evaluate("""document.dispatchEvent(new CustomEvent("personal-shelves", {detail: {
                favorite: [1], later: [], reading: [], custom: [],
                pins: [{kind:"smart", id:1, name:"Pinned", url:"/smart"}]
            }}))""")
            self.assertEqual(boxes(), before)
            self.assertEqual(errors, [])
        finally:
            page.close()
