"""The shell must be in its final position even before footer scripts arrive."""
import unittest

if __package__:
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class NavigationStabilityTest(unittest.TestCase):
    def test_native_book_grids_skip_legacy_plugins(self):
        for section in ("newest", "search"):
            self.assertNotIn("libs/plugins.js", library_page(section=section))
            self.assertIn("libs/plugins.js", library_page(section=section, theme=0))

    def test_theme_icons_reuse_the_bundled_bootstrap_glyphs(self):
        html = """<!doctype html>
            <link rel="stylesheet" href="/static/css/libs/bootstrap.min.css">
            <body class="shelf">
            <div id="nav_hot"><span class="glyphicon glyphicon-fire"></span></div>
            <div id="nav_cat"><span class="glyphicon glyphicon-inbox"></span></div>
            <a id="readbtn"><span class="glyphicon glyphicon-book"></span></a>
            <div class="container-fluid"><div><div class="col-sm-10"><div class="discover">
              <div class="shelf-btn-group"><a href="/order"></a></div>
            </div></div></div></div>
            <div id="DeleteShelfDialog"><div class="modal-dialog"><div class="modal-content">
              <div class="modal-header"></div></div></div></div>
            <div id="ShutdownDialog"><div class="modal-dialog"><div class="modal-content">
              <div class="modal-header"></div></div></div></div>"""
        icons = {"#nav_hot span": "fire", "#nav_cat span": "tags", "#readbtn span": "book",
                 ".shelf-btn-group a": "sort-by-attributes", "#DeleteShelfDialog .modal-header": "exclamation-sign",
                 "#DeleteShelfDialog": "remove", "#ShutdownDialog .modal-header": "off"}
        with sync_playwright() as pw, pw.chromium.launch(channel="chrome") as browser:
            page = browser.new_page()
            page.route("**/*", lambda route: serve_library(route, html))
            page.goto(SITE)
            reference = page.evaluate("""names => names.map(name => {
                const icon = document.createElement('span');
                icon.className = 'glyphicon glyphicon-' + name;
                document.body.append(icon);
                return getComputedStyle(icon, '::before').content;
            })""", list(icons.values()))
            page.add_style_tag(url="/static/css/caliBlur.css")
            actual = page.evaluate("""selectors => selectors.map(selector => {
                const style = getComputedStyle(document.querySelector(selector), '::before');
                return style.fontFamily.includes('Glyphicons Halflings') && style.content;
            })""", list(icons))
            self.assertEqual(actual, reference)
            self.assertEqual(page.evaluate("""document.fonts.load('16px "Glyphicons Halflings"')
                .then(fonts => fonts.length)"""), 1)

    def test_dark_canvas_before_theme_and_during_navigation(self):
        html = library_page()
        self.assertNotIn('name="color-scheme"', library_page(theme=0))
        self.assertLess(html.index('name="color-scheme"'), html.index('rel="stylesheet"'))
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                options = dict(channel="chrome") if engine == pw.chromium else {}
                with engine.launch(**options) as browser:
                    page = browser.new_page()
                    page.add_init_script("""
                        window.canvasFrames = new Set();
                        requestAnimationFrame(function sample() {
                            if (document.body) canvasFrames.add(getComputedStyle(document.body).backgroundColor);
                            requestAnimationFrame(sample);
                        });
                    """)
                    page.route("**/*", lambda route: serve_library(route, html))
                    # Keep Bootstrap and the light base styles, then apply the theme late.
                    page.route("**/caliBlur.css", lambda route: route.fulfill(body="", content_type="text/css"))
                    page.goto(SITE)
                    page.wait_for_function("window.canvasFrames.size > 0")
                    self.assertEqual(page.evaluate("Array.from(window.canvasFrames)"), ["rgb(25, 26, 28)"])
                    page.unroute("**/caliBlur.css")
                    page.add_style_tag(url="/static/css/caliBlur.css")
                    self.assertEqual(page.evaluate("getComputedStyle(document.body).backgroundColor"),
                                     "rgb(71, 71, 71)")
                    if page.evaluate("!!window.navigation"):
                        states = page.evaluate("""() => {
                            const rule = document.getElementById("library-transitions");
                            return ["/read/7/cbz", "/web.index", "/book/7", "/login"].map(path => {
                                const destination = {url: new URL(path, location.href).href};
                                navigation.dispatchEvent(Object.assign(new Event("navigate"), {destination}));
                                return rule.disabled;
                            });
                        }""")
                        self.assertEqual(states, [True, False, False, True])
                    skipped = page.evaluate("""async () => {
                        let count = 0;
                        let reject;
                        const unhandled = [];
                        window.addEventListener("unhandledrejection", e => unhandled.push(e.reason.name));
                        const viewTransition = {
                            ready: new Promise((resolve, fail) => { reject = fail; }),
                            skipTransition() {
                                count++;
                                reject(new DOMException("Skipped", "AbortError"));
                            }
                        };
                        function reveal() {
                            dispatchEvent(Object.assign(new Event("pagereveal"), {viewTransition}));
                            return count;
                        }
                        function show(persisted) {
                            dispatchEvent(new PageTransitionEvent("pageshow", {persisted}));
                            return reveal();
                        }
                        const counts = [show(false), show(true), reveal()];
                        await new Promise(resolve => setTimeout(resolve, 50));
                        return [counts, unhandled];
                    }""")
                    self.assertEqual(skipped, [[0, 1, 1], []])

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
