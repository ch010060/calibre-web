"""Exact searches use the library, including when the engine window is full."""
import unittest
from unittest.mock import patch

from sqlalchemy import text

import test_library_query as fixture
from cps import ai_tags, db, search, search_cache, smart_filters, ub


class ExactSearchTest(unittest.TestCase):
    def setUp(self):
        fixture.LibraryQueryTest.setUp(self)
        self.library.config.ai_search_enabled = True
        self.library.config.config_columns_to_ignore = ""
        self.addCleanup(search_cache.clear)
        with self.library.session.bind.begin() as con:
            con.execute(text("PRAGMA query_only=OFF"))
            ub.AITag.__table__.create(con)
            con.execute(db.Books.__table__.update().values(uuid=db.Books.id))
            con.execute(db.Books.__table__.insert(), [
                dict(id=i, title="River", sort="B", author_sort="A", series_index=1) for i in range(9, 1011)])
            con.execute(db.Languages.__table__.insert(), [dict(id=1, lang_code="zho"), dict(id=2, lang_code="jpn")])
            con.execute(db.books_languages_link.insert(), [dict(book=i, lang_code=2 if i == 4 else 1)
                                                           for i in range(1, 1011)])
            con.execute(db.Tags.__table__.insert(), [
                dict(id=3, name="分類:同人誌"), dict(id=4, name="其他:單行本"),
                dict(id=5, name="翻譯者:單行本"), dict(id=6, name="地點:海岸")])
            con.execute(db.books_tags_link.insert(), [
                dict(book=i, tag=3) for i in range(1, 1011)] +
                [dict(book=1, tag=4), dict(book=2, tag=5), dict(book=1, tag=6)])
            con.execute(ub.AITag.__table__.insert(), [
                dict(book_id=i, book_uuid=str(i) if i != 5 else "old", tag_id=6, tag_name="地點:海岸", state=state)
                for i, state in [(1, "accepted"), (2, "pending"), (3, "promoted"), (4, "accepted"),
                                 (5, "accepted"), (8, "accepted")]])
            con.execute(text("PRAGMA query_only=ON"))
        for mock in (patch.object(search.meili, "is_enabled", return_value=True),
                     patch.object(search.meili, "search", return_value={"hits": [{"id": 2}]}),
                     patch.object(search.meili, "ai_hybrid_search", return_value=([2, 1], 2)),
                     patch.object(ub, "store_combo_ids"),
                     patch.object(smart_filters, "calibre_db", self.library),
                     patch.object(smart_filters, "current_user", fixture.web.current_user),
                     patch.object(ai_tags, "current_user", fixture.web.current_user)):
            mock.start()
            self.addCleanup(mock.stop)

    def page(self, term, offset=0, **params):
        with self.app.test_request_context("/", query_string=params):
            search.g.user = fixture.web.current_user
            result = search.render_search_results(term, offset, None, 10)
            return [x.Books.id for x in result["entries"]], result["result_count"], result.get("rank")

    def test_language_intersection_crosses_window_with_stable_pages(self):
        first, count, rank = self.page("中文同人誌", ai=1)
        self.assertEqual(count, 1008)
        self.assertEqual(len(first), 10)
        self.assertEqual(self.page("中文同人誌", 1000, ai=1, rank=rank)[:2], ([10, 9, 7, 6, 5, 3, 2, 1], 1008))
        self.assertEqual(self.page("日語 同人本")[0], [4])
        self.assertEqual(self.page("中文", stars=5)[0], [3])
        self.assertEqual(self.page("日文", stars=5)[1], 0)
        self.assertEqual(self.page("單行本")[0], [1])
        self.assertEqual(self.page("系列：City 10")[0], [4, 3, 2, 1])
        search.meili.ai_hybrid_search.assert_not_called()
        search.meili.search.assert_not_called()

    def test_ai_tag_requires_live_identity_and_manual_precedence(self):
        self.assertEqual(self.page("地點：海岸")[0], [1, 4, 3])
        self.assertEqual(self.page("標籤:地點:海岸")[1], 3)
        self.assertEqual(self.page("海岸")[0], [1, 4, 3, 2])
        self.assertEqual(self.page("海岸不要星空原野")[0], [2])

    def test_unique_creator_first_keeps_relative_order(self):
        with patch.object(search.creator_identity, "unique_book_ids", return_value={1, 3, 8}):
            self.assertEqual(self.page("筆名", ai=1)[0], [1, 3, 2])

    def test_keyword_window_keeps_order_and_finds_literal_tail(self):
        search.meili.search.return_value = {"hits": [{"id": i} for i in range(9, 1009)],
                                            "estimatedTotalHits": 1000}
        self.assertEqual(self.page("River", 1000)[:2], ([1010, 1009], 1002))
        self.assertEqual(self.page("River")[0], list(range(9, 19)))
        self.assertEqual(self.page("River", stars=5)[1], 0)

    def test_rank_expires_on_ai_demotion(self):
        term = "地點:海岸"
        rank = self.page(term)[2]
        with self.library.session.bind.begin() as con:
            con.execute(text("PRAGMA query_only=OFF"))
            con.execute(ub.AITag.__table__.update().where(ub.AITag.book_id == 4).values(state="pending"))
            con.execute(text("PRAGMA query_only=ON"))
        with self.app.test_request_context("/", query_string=dict(rank=rank)):
            search.g.user = fixture.web.current_user
            self.assertIsNone(search.ranked_ids(term))
        self.assertEqual(self.page(term)[0], [1, 3])
