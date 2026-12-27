"""Whole-result refinements must survive replay without storing visible IDs in smart shelves."""
import unittest
from unittest.mock import patch

import test_library_query as library
import test_search_exact as fixture
from cps import jinjia, search, search_panel, smart_filters


class SearchPanelTest(unittest.TestCase):
    setUp = fixture.ExactSearchTest.setUp
    page = fixture.ExactSearchTest.page

    def test_intersection_and_replay(self):
        params = dict(tag=["3", "6"], serie="1")
        ids, count, rank = self.page("同人誌", **params)
        self.assertEqual((ids, count), ([4, 3, 1], 3))
        self.assertEqual(self.page("同人誌", ai_tags="0", **params)[0], [1])
        self.assertEqual(self.page("地點：海岸", ai_tags="0")[0], [1])
        self.assertEqual(self.page("同人誌", favorite="1")[0], [2])
        self.assertEqual(self.page("同人誌", later="1")[0], [7, 3, 2, 1])
        self.assertIn(7, self.page("系列:City 2", book_lang="zh")[0])
        with self.app.test_request_context("/", query_string=dict(params, rank=rank)):
            search.g.user = library.web.current_user
            self.assertEqual(search.ranked_ids("同人誌"), ids)
            search.g.search_rank = rank
            search.request.view_args["data"] = "search"
            self.assertEqual(jinjia.url_for_other_page(2).count("tag="), 2)
        with self.app.test_request_context("/", query_string=dict(params, rank=rank, ai_tags="0")):
            search.g.user = library.web.current_user
            self.assertIsNone(search.ranked_ids("同人誌"))

    def test_counts_and_saved_criteria(self):
        with self.app.test_request_context("/", query_string=dict(tag=["6"], book_lang="zh")):
            search.g.user = library.web.current_user
            ids = search_panel.refine([3, 2, 1])
            self.assertEqual(ids, [3, 1])
            counts = search_panel.facets(ids)
            self.assertEqual(next(x["count"] for x in counts["tags"] if x["id"] == "6"), 2)
            self.assertNotIn("Hidden", {x["name"] for x in counts["tags"]})
            with patch.object(search_panel.smart_filters, "has_page_counts", return_value=False):
                panel = search_panel.context("中文同人誌", None, ids, "")
            rules = smart_filters.normalize(panel["rules"])
            self.assertEqual(rules["source"], dict(kind="search", term="中文同人誌", ai_tags=True))
            self.assertEqual({b.id for b in smart_filters.query(rules)}, {3, 1})
            search.meili.ai_hybrid_search.assert_not_called()
            self.assertIn("中文同人誌", smart_filters.summary(rules))

    def test_distinguish_origin_from_custom_tag(self):
        from sqlalchemy import text
        from cps import db
        with self.library.session.bind.begin() as con:
            con.execute(text("PRAGMA query_only=OFF"))
            con.execute(db.Tags.__table__.insert(), [dict(id=7, name="原作:Sea"), dict(id=8, name="Sea")])
            con.execute(db.books_tags_link.insert(), [dict(tag=7, book=3), dict(tag=8, book=1)])
            con.execute(text("PRAGMA query_only=ON"))
        self.assertEqual(self.page("標籤:Sea")[0], [1])
        self.assertEqual(self.page("原作 ： Sea")[0], [3])
        self.assertEqual(self.page("原作:Missing")[0], [])
        self.assertEqual(self.page("Sea")[0], [3, 1, 2])

    def test_title_shelf(self):
        with self.app.test_request_context("/"):
            for term in ("「海 10」", "書名：海 10", 'title:"海 10"'):
                source = dict(kind="search", term=term, ai_tags=True)
                self.assertEqual(smart_filters.query(dict(source=source)).one().id, 1)
            for term in ("書名：海 ２", "「海 ２」"):
                source = dict(kind="search", term=term, ai_tags=True)
                self.assertEqual({b.id for b in smart_filters.query(dict(source=source))}, {2, 4})

    def test_sql_fallback_facets_include_later_pages(self):
        with self.app.test_request_context("/"), patch.object(search.meili, "is_enabled", return_value=False):
            search.g.user = library.web.current_user
            search.g.current_theme = 1
            result = search.render_search_results("海", 0, None, 1)
            self.assertEqual(len(result["entries"]), 1)
            options = result["search_panel"]
            self.assertEqual({s["id"] for s in options["series"]}, {"1", "2", "3"})
            self.assertNotIn("Hidden", {t["name"] for t in options["tags"]})
        with self.app.test_request_context("/?book_lang=zh"), patch.object(search.meili, "is_enabled", return_value=False):
            result = search.render_search_results("海", 0, ([library.db.Books.id], "abc"), 2)
            self.assertEqual([r.Books.id for r in result["entries"]], [1, 2])
            self.assertFalse(result.get("relevance_order"))
            self.assertIsNone(result.get("rank"))
            reverse = search.render_search_results("海", 0, ([library.db.Books.id.desc()], "zyx"), 2)
            self.assertEqual([r.Books.id for r in reverse["entries"]], [7, 6])

    def test_explicit_identity_and_literal_shelf_replay(self):
        from sqlalchemy import text
        from cps import db
        with self.library.session.bind.begin() as con:
            con.execute(text("PRAGMA query_only=OFF"))
            con.execute(db.Tags.__table__.insert(), [dict(id=7, name="地點：海岸"), dict(id=8, name="系列:City 10")])
            con.execute(db.books_tags_link.insert(), [dict(tag=7, book=2), dict(tag=8, book=5)])
            con.execute(db.Books.__table__.update().where(db.Books.id == 6).values(title="City 10 guide"))
            con.execute(text("PRAGMA query_only=ON"))
        for term, expected in (("標籤:地點：海岸", [2]), ("標籤:地點:海岸", [1, 4, 3]),
                               ("系列:City 10", [4, 3, 2, 1]), ("標籤:系列:City 10", [5])):
            with self.subTest(term=term):
                self.assertEqual(self.page(term)[0], expected)
        with self.app.test_request_context("/"):
            search.g.user = library.web.current_user
            for term, expected in (("系列:City 10", {1, 2, 3, 4}), ("City 10", {1, 2, 3, 4, 5, 6})):
                source = dict(kind="search", term=term, ai_tags=True)
                self.assertEqual({book.id for book in smart_filters.query(dict(source=source))}, expected)

    def test_shelf_keeps_sql_only_hits_and_respects_visibility(self):
        # Simulate a searchable custom column on a visible book and a restricted book.
        books = library.db.Books
        sql = self.library.session.query(books).filter(books.id.in_([4, 8]))
        with self.app.test_request_context("/"), patch.object(self.library, "search_query", return_value=sql):
            search.g.user = library.web.current_user
            source = dict(kind="search", term="custom-only", ai_tags=True)
            self.assertEqual(smart_filters.query(dict(source=source)).one().id, 4)
            source["term"] = "原作:Missing"
            self.assertEqual(smart_filters.query(dict(source=source)).count(), 0)

    def test_reject_invalid_filters(self):
        for params in (dict(tag="2"), dict(tag="999"), dict(min_pages=20, max_pages=2),
                       dict(tag=list(range(1, 27))), dict(ai_tags="no"), dict(later="2")):
            self.assertEqual(self.page("同人誌", **params)[:2], ([], 0))
        for source in (dict(term=""), dict(term="*", ai_tags=1), dict(term="漫畫", ai_tags=True, id=2)):
            with self.assertRaises(ValueError):
                smart_filters.normalize(dict(source=dict(kind="search", **source)))
