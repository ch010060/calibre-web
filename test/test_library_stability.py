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
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                browser = engine.launch(**({"channel": "chrome"} if engine == pw.chromium else {}))
                try:
                    for section, width in (("search", 834), ("newest", 900), ("personal-favorite", 1440),
                                           ("search", 375), ("author", 960), ("shelf", 1024)):
                        with self.subTest(engine=engine.name, section=section, width=width):
                            self.check_layout(browser, section, width)
                finally:
                    browser.close()

    def check_layout(self, browser, section, width):
        html = library_page(section, relevance=section == "search", metadata=True,
                            user_settings={"personal_home": {"sizes": {"desktop": 112}}})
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

        page = browser.new_page(viewport={"width": width, "height": 1000})
        page.set_default_timeout(5000)
        page.add_init_script("""for (const mode of ["landscape", "portrait"])
            localStorage.setItem("caliBlur.sidebar.1." + mode, "collapsed");""")
        page.route("**/*", serve)
        try:
            with page.expect_request("**/cover-density.js*"):
                page.goto(SITE, wait_until="commit")
            page.wait_for_function("document.readyState === 'interactive' || document.readyState === 'complete'")
            before = positions()
            serve_library(held["script"], html)
            page.wait_for_load_state("domcontentloaded")
            after = positions()
            self.assertTrue(any(before))
            for old, new in zip(before, after):
                if old is not None:
                    self.assertEqual(old, new)
            self.assertTrue(images)
            for route in images:
                route.fulfill(content_type="image/svg+xml", body=(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="320"/>'))
            page.wait_for_load_state()
            self.assertEqual(after, positions())
        finally:
            page.close()
