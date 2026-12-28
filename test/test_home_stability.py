"""First shelf geometry before deferred JS, cover decoding and shelf membership."""
from unittest import TestCase, skipUnless

if __package__:
    from . import test_home_density as fixture
else:
    import test_home_density as fixture


@skipUnless(fixture.sync_playwright, "Browser probes need Playwright")
class HomeStabilityTest(TestCase):
    def test_shelf_slots_survive_slow_scripts_and_covers(self):
        site = fixture.HomeDensityTest()
        self.addCleanup(site.doCleanups)
        site.setUp()
        with fixture.sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                browser = engine.launch(**({"channel": "chrome"} if engine == pw.chromium else {}))
                try:
                    screens = [(390, 900, 1), (834, 900, 1), (1440, 900, 1)]
                    screens.extend((round(3840 / d), round(2160 / d), d) for d in (1, 1.25, 1.5, 1.75, 2))
                    for width, height, scale in screens:
                        with self.subTest(engine=engine.name, width=width, scale=scale):
                            self.check_page(browser, site, width, height, scale)
                finally:
                    browser.close()

    def check_page(self, browser, site, width, height, scale):
        page = browser.new_page(viewport=dict(width=width, height=height), device_scale_factor=scale,
                                has_touch=width < 1000)
        page.set_default_timeout(4000)
        page.route("**/*", site.serve)
        images, scripts, density, membership = [], [], [], []
        page.route("**/cover-density.js*", density.append)
        page.route("**/web.personal_shelves_api", membership.append)
        page.route("**/personal-home.js*", scripts.append)
        page.route("**/cover/**", images.append)
        with page.expect_request("**/cover-density.js*"), page.expect_request("**/personal-home.js*"):
            page.goto(fixture.SITE, wait_until="commit")
        page.locator("#ph-content .ph-loading h1").wait_for()
        heading = """() => {
            const title = document.querySelector('#ph-content h1');
            const range = document.createRange();
            const text = Array.from(title.childNodes).find(n => n.nodeType === 3 && n.textContent.trim());
            range.selectNodeContents(text);
            const {x, y} = range.getBoundingClientRect();
            return [text.textContent.trim(), x, y];
        }"""
        before = page.evaluate(heading)
        with page.expect_request("**/web.personal_shelves_api"):
            density[0].fallback()
        self.assertEqual(before, page.evaluate(heading))
        with page.expect_request("**/cover/**"):
            scripts[0].fallback()
        page.locator(".ph-count").wait_for()
        self.assertEqual(before, page.evaluate(heading))
        geometry = """async () => {
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            return Array.from(document.querySelectorAll('#ph-content :is(h1,h2,.ph-tools,.ph-cover,.ph-rail)'),
                el => {
                    const {x, y, width, height} = el.getBoundingClientRect();
                    return [x, y, width, height];
                });
        }"""
        slots = page.evaluate(geometry)
        membership[0].fulfill(json={"favorite": [1], "later": [], "custom": []})
        page.wait_for_function("window.PersonalShelves.get()?.favorite[0] === 1")
        self.assertEqual(slots, page.evaluate(geometry))
        self.assertTrue(images)
        page.unroute("**/cover/**")
        for route in images:
            route.fulfill(content_type="image/svg+xml",
                          body='<svg xmlns="http://www.w3.org/2000/svg" width="640" height="320"/>')
        page.wait_for_function("document.querySelector('.ph-cover img').naturalWidth === 640")
        self.assertEqual(slots, page.evaluate(geometry))
        image = page.locator(".ph-cover img").first
        self.assertTrue(image.evaluate("""img => img.clientWidth === img.parentElement.clientWidth &&
            img.clientHeight === img.parentElement.clientHeight && getComputedStyle(img).objectFit === 'contain'"""))
        if width >= 1920:
            self.assertIn("/lg?", image.get_attribute("src"))
        page.close()
