"""All-page search refinement using the library templates and isolated browser fixtures."""
import unittest
from urllib.parse import parse_qs, urlsplit

from test_library_controls import SITE, library_page, serve_library, sync_playwright


def search_results(total=121, user_settings=None):
    values = dict(tag=["2", "3"], favorite="1", book_lang="ja", ai_tags="0", quick="sea", serie="7")
    panel = dict(values=values, facets_url="/facets", page_counts=True, error="",
                 rules=dict(source=dict(kind="search", term="sea & sky", ai_tags=False),
                            quick="sea", favorite=True, book_lang="ja",
                            advanced=dict(include_serie=["7"], include_tag=values["tag"], ai_tags="0")),
                 tags=[dict(id="2", name="Blue", count=6), dict(id="3", name="Wave", count=4)],
                 series=[dict(id="7", name="Sea", count=5)],
                 hero=dict(name="Star", kind="作者", href="/creator", avatar="/cover/1", banner="/cover/2", count=18))
    return library_page(section="search", rank="token", current=1, total=total, metadata=True, relevance=True,
                        search_panel=panel, params=dict(values, ai="1"), user_settings=user_settings)


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class SearchPanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def library(self, width=1366, total=121, failures=None, user_settings=None):
        html = search_results(total, user_settings)
        requests = []
        errors = []

        def serve(route):
            if urlsplit(route.request.url).path.startswith("/book/"):
                return route.fulfill(content_type="text/html", body=(
                    "<!doctype html><style>@view-transition { navigation: auto; }</style><p>Gallery</p>"))
            if urlsplit(route.request.url).path.startswith("/search/"):
                return route.fulfill(content_type="text/html", body="<p>Search</p>")
            if urlsplit(route.request.url).path == "/facets":
                requests.append(route.request.url)
                if failures:
                    return route.fulfill(status=failures.pop())
                return route.fulfill(json=dict(tags=[dict(id="4", name="Sky", count=2)], series=[]))
            return serve_library(route, html)

        page = self.browser.new_page(viewport=dict(width=width, height=850), has_touch=width < 1024)
        self.addCleanup(page.close)
        self.addCleanup(self.assertEqual, errors, [])
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", serve)
        page.goto(SITE)
        self.assertEqual(requests, [])
        return page, requests

    def test_phone_default_respects_existing_per_device_size(self):
        for size, expected in (({}, "3"), ({"phone": 180}, "2")):
            page, _ = self.library(390, user_settings=dict(personal_home=dict(sizes=size)))
            self.assertEqual(page.locator("#row-grid").evaluate("el => el.style.getPropertyValue('--cover-count')"),
                             expected)
            self.assertEqual(page.locator(".search-face").bounding_box()["width"], 57)
            self.assertGreater(page.locator(".search-art").bounding_box()["width"], 250)

    def test_ranked_grid_restores_first_history_entry(self):
        page, _ = self.library()
        pane = page.locator(".col-sm-10:has(.library-results)")
        self.assertIn("rank=token", page.locator(".library-toolbar .library-next").get_attribute("href"))
        book = page.locator("#row-grid .library-title-link").last
        book.scroll_into_view_if_needed()
        top = pane.evaluate("el => el.scrollTop")
        self.assertGreater(top, 0)
        book.click()
        page.wait_for_url("**/book/*")
        page.evaluate("() => document.activeViewTransition?.finished")
        page.go_back()
        page.wait_for_function("y => Math.abs(document.querySelector('.col-sm-10:has(.library-results)').scrollTop - y) < 2",
                               arg=top, timeout=3000)
        self.assertIn("rank=token", page.url)
        page.evaluate("() => document.activeViewTransition?.finished")
        self.assertEqual(page.locator("#refine-tags input:checked").count(), 2)

    def test_jump_preserves_all_selected_tag_keys_and_rank(self):
        page, requests = self.library(834)
        page.locator(".library-toolbar .library-jump").tap()
        page.fill("#library-page-number", "2")
        page.press("#library-page-number", "Enter")
        page.wait_for_url("**/search/new/7/2?*")
        params = parse_qs(urlsplit(page.url).query)
        self.assertEqual(params["rank"], ["token"])
        self.assertEqual(params["tag"], ["2", "3"])
        self.assertEqual(params["ai_tags"], ["0"])
        self.assertEqual(requests, [])

    def test_apply_repeated_tags_to_first_page_and_keep_drafts_out_of_mode_switch(self):
        page, requests = self.library()
        self.assertEqual(page.locator(".search-creator").get_attribute("href"), "/creator")
        self.assertEqual(page.locator("[data-smart-save=search]").count(), 1)
        url = page.locator(".search-chip").first.get_attribute("href")
        self.assertEqual(parse_qs(urlsplit(url).query)["tag"], ["3"])
        self.assertFalse(page.locator("#shelf-actions").count())
        page.locator("#open-refine").click()
        page.locator("#refine-tags [value='4']").check()
        page.locator("#library-filter [name=read_state]").select_option("unread")
        page.locator("#library-filter [name=min_pages]").fill("20")
        self.assertEqual(page.locator(".search-modes [name=tag]").count(), 2)
        self.assertEqual(page.locator("#row-grid .book[hidden]").count(), 0)
        page.locator("#library-filter [type=submit]").click()
        self.assertEqual(len(requests), 1)
        self.assertEqual(urlsplit(page.url).path, "/search/new")
        self.assertEqual(parse_qs(urlsplit(page.url).query),
                         dict(query=["sea & sky"], ai=["1"], read_state=["unread"], quick=["sea"],
                              tag=["2", "3", "4"], ai_tags=["0"], favorite=["1"], min_pages=["20"],
                              serie=["7"], book_lang=["ja"]))

    def test_empty_results_and_expired_facets_keep_selected_values(self):
        page, _ = self.library(width=390, total=0, failures=[409, 503])
        self.assertTrue(page.locator("#library-feedback span").first.is_visible())
        page.locator("#open-refine").tap()
        page.locator("#retry-facets").tap()
        page.wait_for_function("document.querySelector('#search-refine [role=status]').textContent.includes('過期')")
        self.assertEqual(page.locator("#refine-tags input:checked").count(), 2)
        self.assertFalse(page.locator("#retry-facets").is_visible())

    def test_compact_layout_and_cancel_restore(self):
        for width in (390, 834, 1366):
            with self.subTest(width=width):
                page, requests = self.library(width)
                page.locator("#search-dense").click()
                self.assertTrue(page.locator(".search-compact").count())
                self.assertTrue(page.locator(".library-results").evaluate("e => e.scrollWidth <= e.clientWidth"))
                page.locator("#open-refine").click()
                page.locator("#refine-tags [value='4']").check()
                page.keyboard.press("Escape")
                page.locator("#open-refine").click()
                self.assertFalse(page.locator("#refine-tags [value='4']").is_checked())
                self.assertEqual(len(requests), 1)
                self.assertTrue(page.locator(".refine-fields").evaluate("e => e.scrollWidth <= e.clientWidth"))
