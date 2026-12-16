"""WebKit resize regression on the ranked search page with synthetic metadata."""
import unittest
from pathlib import Path

if __package__:
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    from test_library_controls import SITE, library_page, serve_library, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class WebKitSearchTest(unittest.TestCase):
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
