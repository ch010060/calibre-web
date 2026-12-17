"""The language quick filter narrows visible books, independently of badge preferences."""
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import test_nf4_navigation as navigation
import test_smart_filters as fixture


class LanguageFilterTest(unittest.TestCase):
    def setUp(self):
        fixture.SmartFiltersTest.setUp(self)
        db = fixture.db
        self.sql.execute(db.Languages.__table__.insert(), [
            dict(id=2, lang_code=" ZHO "), dict(id=3, lang_code="chi"), dict(id=4, lang_code="jpn")])
        self.sql.execute(db.books_languages_link.insert(), [
            dict(book=book, lang_code=code) for book, code in
            [(1, 2), (1, 3), (2, 2), (2, 4), (4, 2), (5, 2)]])
        self.user.view_settings = {"language_badges": []}
        self.user.show_detail_random = lambda: False

    def test_query_before_pagination_and_adv_search(self):
        db, search = fixture.db, fixture.search
        with self.app.test_request_context("/?book_lang=zh"), \
                patch.object(search, "_", lambda msg, **kwargs: msg % kwargs), \
                patch.object(search, "render_title_template", lambda template, **kwargs: kwargs):
            # Book 1 has two aliases, 4 is archived and 5 is hidden.
            for page in (1, 2):
                rows, _, pagination = search.calibre_db.fill_indexpage(page, 1, db.Books, True, [db.Books.id], True)
                self.assertEqual(pagination.total_count, 2)
                self.assertEqual([row.Books.id for row in rows], [page])
            result = search.render_adv_search_results({"book_title": "Book"}, 1, ([db.Books.id], "new"), 1)
            self.assertEqual(result["result_count"], 2)
            self.assertEqual([row.Books.id for row in result["entries"]], [2])

    def test_persisted_language_and_empty_metadata(self):
        with self.app.test_request_context("/"):
            self.assertEqual(fixture.SmartFiltersTest.ids(self, book_lang="ja"), [2])
            self.assertEqual(fixture.SmartFiltersTest.ids(self, book_lang="zh", stars="4"), [1])
            self.assertEqual(fixture.SmartFiltersTest.ids(self, book_lang="unset"), [3])
            self.assertIn("中文", fixture.smart_filters.summary({"book_lang": "zh"}))
            with self.assertRaises(ValueError):
                fixture.smart_filters.normalize({"book_lang": "bogus"})


@unittest.skipUnless(navigation.sync_playwright, "Browser probes need Playwright")
class LanguageNavigationTest(unittest.TestCase):
    def setUp(self):
        pw = navigation.sync_playwright().start()
        self.addCleanup(pw.stop)
        self.browser = pw.chromium.launch(channel="chrome")
        self.addCleanup(self.browser.close)

    def test_sort_page_and_clear_keep_the_same_document(self):
        page = navigation.CollectionNavigationTest.open(self, touch=True)
        field = "#library-filter [name=book_lang]"
        page.select_option(field, "ja")
        page.wait_for_url("**/*book_lang=ja")
        page.locator(".library-sort summary").click()
        page.locator(".library-sort #asc").click()
        page.wait_for_url("**/newest/abc/7?book_lang=ja")
        page.locator(".library-toolbar .library-next").click()
        page.wait_for_url("**/newest/abc/7/2?*book_lang=ja")
        self.assertEqual(page.input_value(field), "ja")
        page.locator("#library-filter button[type=reset]").click()
        page.wait_for_url("**/newest/abc/7")
        self.assertEqual(page.input_value(field), "")
        self.assertEqual(len(self.docs), 1)

    def test_advanced_language_filter_keeps_snapshot_and_hides_unfiltered_bulk_action(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(4000)

        def respond(route):
            url = urlsplit(route.request.url)
            if url.path.startswith("/advsearch/"):
                html = navigation.library_page(section="advsearch", metadata=True, current=1,
                                               params=dict(parse_qsl(url.query)))
                return route.fulfill(body=html, content_type="text/html")
            return navigation.serve_library(route, "")

        page.route("**/*", respond)
        page.goto(navigation.SITE + "/advsearch/new?query=sample")
        self.assertTrue(page.is_visible("#shelf-actions"))
        page.select_option("#library-filter [name=book_lang]", "zh")
        page.wait_for_url("**/advsearch/new?query=sample&book_lang=zh")
        self.assertFalse(page.is_visible("#shelf-actions"))
