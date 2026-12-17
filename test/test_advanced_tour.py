"""Exercise the voluntary tour against the search template with synthetic tags."""
import unittest
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


def render_search(personal):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=str, get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str,
                       last_modified=str, url_for_other_page=str)
    env.globals.update(_=str, csrf_token=lambda: "synthetic", get_flashed_messages=lambda **kw: [],
                       url_for=lambda endpoint, **kw: "/static/" + kw["filename"] if endpoint == "static" else "/" + endpoint)
    user = dict(id=7, is_authenticated=True, is_anonymous=False, locale="zh_Hant_TW", role_upload=lambda: False,
                role_admin=lambda: False, role_viewer=lambda: True, check_visibility=lambda _: True, name="Reader",
                tour_pending=lambda kind, device: kind == "advanced")
    tags = [dict(id=str(i), name=f"Color:{i}", label=str(i), group="Color", count=2) for i in range(1, 25)]
    return env.get_template("search_form.html").render(
        instance="Test", title="Search", sidebar=[], page="advsearch",
        g=dict(user=user, current_theme=1, shelves_access=[], constants=dict(EXTENSIONS_AUDIO=[])),
        as_tags=tags, as_url="/options", as_personal=personal, languages=[], series=[], shelves=[], extensions=[], cc=[])


class AdvancedTourTest(unittest.TestCase):
    def test_no_tour_without_personal_controls(self):
        html = render_search(None)
        self.assertNotIn("as-tour-help", html)
        self.assertNotIn("operation-tour", html)

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_webkit_can_submit_on_first_tap_after_tour(self):
        html = render_search(dict(pins=[], hidden=[], presets=[]))

        def handle(route):
            path = urlsplit(route.request.url).path
            if path == "/options":
                return route.fulfill(json={"total": 12, "counts": {}, "steps": [12]})
            if path == "/web.complete_tour":
                return route.fulfill(json={"ok": True})
            return serve_library(route, html)

        with sync_playwright() as pw:
            browser = pw.webkit.launch()
            page = browser.new_page(viewport=dict(width=320, height=568), has_touch=True, is_mobile=True)
            page.set_default_timeout(5000)
            page.route("**/*", handle)
            page.goto(SITE)
            page.locator("#as-tour-start").tap()
            page.locator("[data-tour-skip]").tap()
            page.locator("#book_title").fill("Blue")
            page.locator("#adv_submit", has_text="12").wait_for()
            with page.expect_request("**/search.advanced_search_form") as submitted:
                page.locator("#adv_submit").tap()
            self.assertIn("book_title=Blue", submitted.value.post_data)
            browser.close()

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_opt_in_and_replay_preserve_filters(self):
        html = render_search(dict(pins=[], hidden=[], presets=[]))
        saves = []

        def handle(route):
            path = urlsplit(route.request.url).path
            if path == "/options":
                return route.fulfill(json={"total": 2, "counts": {"1": 2}, "steps": [3, 2]})
            if path == "/web.complete_tour":
                saves.append(route.request.post_data_json)
                return route.fulfill(json={"ok": True})
            return serve_library(route, html)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            for width, height, touch in [(390, 844, True), (568, 320, True), (1440, 900, False)]:
                with self.subTest(width=width):
                    saves.clear()
                    page = browser.new_page(viewport=dict(width=width, height=height), has_touch=touch,
                                            reduced_motion="reduce")
                    page.set_default_timeout(5000)
                    page.route("**/*", handle)
                    page.goto(SITE)
                    tour = page.locator("#operation-tour")
                    self.assertFalse(tour.is_visible())
                    self.assertTrue(page.locator("#as-tour-invite").is_visible())
                    self.assertEqual(page.locator("#search #operation-tour, #home-tour-help").count(), 0)
                    page.locator("#book_title").fill("Blue")
                    page.locator(".as-tag[data-tag='1']").click()
                    before = page.evaluate("window.advancedSearch.values()")
                    self.assertEqual(before, dict(book_title="Blue", include_tag=["1"]))
                    self.assertEqual(saves, [])
                    if not touch:
                        page.locator("#as-tour-dismiss").click()
                        self.assertFalse(tour.is_visible())
                        page.locator("#as-tour-help").click()
                    else:
                        page.locator("#as-tour-start").click()
                    tour.wait_for()
                    if width == 390:
                        page.set_viewport_size(dict(width=568, height=320))
                        page.wait_for_function("""() => {
                            const box = document.querySelector('.ot-spot').getBoundingClientRect();
                            const author = document.querySelector('#bookAuthor').getBoundingClientRect();
                            return box.top <= author.top && box.bottom >= author.bottom && box.width < 400;
                        }""")
                        page.set_viewport_size(dict(width=width, height=height))
                    for step in range(1, 7):
                        self.assertEqual(tour.locator(".ot-count").inner_text(), f"{step} / 6")
                        box = tour.locator(".ot-spot").bounding_box()
                        self.assertGreater(box["height"], 24, step)
                        self.assertGreaterEqual(box["y"], 0, step)
                        self.assertLessEqual(box["y"] + box["height"], height, step)
                        if step == 6:
                            self.assertIn("儲存", tour.locator("h2").inner_text())
                        tour.locator("[data-tour-next]").click()
                    tour.wait_for(state="hidden")
                    self.assertEqual(page.evaluate("window.advancedSearch.values()"), before)
                    self.assertFalse(page.locator("#as-tour-invite").is_visible())
                    page.locator("#as-tour-help").click()
                    page.keyboard.press("ArrowRight")
                    tour.locator("[data-tour-back]").click()
                    self.assertEqual(tour.locator(".ot-count").inner_text(), "1 / 6")
                    page.keyboard.press("Escape")
                    tour.wait_for(state="hidden")
                    help_button = page.locator("#as-tour-help")
                    self.assertTrue(help_button.evaluate("el => el === document.activeElement"))
                    self.assertGreaterEqual(help_button.bounding_box()["y"], 0)
                    self.assertEqual(saves, [dict(kind="advanced", device="touch" if touch else "desktop")])
                    page.close()
            browser.close()
