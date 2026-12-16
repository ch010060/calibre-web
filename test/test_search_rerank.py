"""Search intent and stable pagination with synthetic, in-memory book metadata."""
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import event, text

import test_library_query as fixture


class SearchRerankTest(TestCase):
    def setUp(self):
        fixture.LibraryQueryTest.setUp(self)
        self.db = fixture.db
        self.search = fixture.search
        with self.library.session.bind.begin() as connection:
            connection.execute(text("PRAGMA query_only=OFF"))
            connection.execute(self.db.Tags.__table__.insert(), [
                dict(id=3, name="地點:海岸"), dict(id=4, name="天氣：晴天"),
                dict(id=5, name="季節:夏日"), dict(id=6, name="海岸線"),
                dict(id=7, name="語言:漢語"), dict(id=8, name="地點:廣場"),
            ])
            connection.execute(self.db.books_tags_link.insert(), [
                dict(book=bid, tag=tid) for bid, tids in (
                    (1, [3, 4]), (2, [4]), (3, [3, 4, 5]), (4, [5, 6]), (5, [7]), (8, [3, 4, 5]), (9, [4])
                ) for tid in tids
            ])
            connection.execute(self.db.Books.__table__.insert(), [
                dict(id=i, title="沿途星光四季紀行" if i == 9 else "Volume {}".format(i),
                     sort="Y", author_sort="B", series_index=0)
                for i in range(9, 322)
            ])
            connection.execute(self.db.Authors.__table__.insert(), dict(id=2, name="River", sort="B"))
            connection.execute(self.db.books_authors_link.insert(), [
                dict(book=i, author=2) for i in range(9, 322)
            ])
            connection.execute(self.db.books_tags_link.insert(), dict(book=240, tag=8))
            connection.execute(text("PRAGMA query_only=ON"))

    def test_joined_and_spaced_tags_and_stable_ties(self):
        ids = [8, 2, 4, 1, 3]
        for term in ("海岸 晴天 夏日", "海岸晴天夏日", "海岸晴天夏日散步", "海岸 晴天 夏日 海岸"):
            with self.subTest(term=term):
                self.assertEqual(self.search._ai_rerank_ids(term, ids), [3, 1, 2, 4])

    def test_preserve_semantics_for_incidental_substrings_and_no_match(self):
        ids = [4, 2, 3, 1]
        for term in ("在海岸邊散步", "一次平靜的旅行", "海岸不要晴天", "夏日 海岸 排除晴天", "  "):
            self.assertEqual(self.search._ai_rerank_ids(term, ids), ids)

    def test_tag_evidence_across_long_cjk_phrases(self):
        for term in ("有沒有走在海岸邊的 晴天散步紀錄", "想看晴天出門散步然後走到海岸的作品"):
            self.assertEqual(self.search._ai_rerank_ids(term, [4, 2, 1]), [1, 2, 4])

    def test_partial_title_needs_independent_tag_evidence(self):
        ids = [1, 3, 9]
        self.assertEqual(self.search._ai_rerank_ids("我想找海岸和晴天的作品", ids), ids)
        self.assertEqual(self.search._ai_rerank_ids("推薦有星光四季的作品", ids), ids)
        self.assertEqual(self.search._ai_rerank_ids("有沒有和星光四季相關的晴天作品", ids), [9, 1, 3])

    def test_longest_tag_and_language_alias_once(self):
        self.assertEqual(self.search._ai_rerank_ids("海岸線夏日", [3, 4]), [4, 3])
        self.assertEqual(self.search._ai_rerank_ids("中文 漢語 晴天", [2, 5]), [2, 5])
        self.assertEqual(self.search._ai_rerank_ids("中文", [2, 5]), [5, 2])

    def test_exact_metadata_and_width_normalization(self):
        for term, first in (("海 ２", 2), ("ÉTÉ", 1), ("City 10", 1), ("南川|澪", 1)):
            self.assertEqual(self.search._ai_rerank_ids(term, [9, 1, 2])[0], first)

    def test_query_count_is_bounded_and_hidden_books_do_not_score(self):
        statements = []
        engine = self.library.session.bind

        def count(*args):
            statements.append(args[2])

        event.listen(engine, "before_cursor_execute", count)
        try:
            ids = self.search._ai_rerank_ids("廣場", list(range(1, 301)))
            self.assertEqual(240, ids[0])
            self.assertNotIn(8, ids)
            self.assertLessEqual(len(statements), 4)
        finally:
            event.remove(engine, "before_cursor_execute", count)

    def test_deep_visible_candidates_rank_before_paging(self):
        self.library.config.ai_search_enabled = True
        self.library.config.config_columns_to_ignore = ""
        ids = list(range(1, 322))
        with patch.object(self.search.meili, "is_enabled", return_value=True), \
                patch.object(self.search.meili, "ai_hybrid_search", return_value=(ids, len(ids))), \
                patch.object(fixture.ub, "store_combo_ids"), \
                patch.object(self.search, "_apply_external_rerank", side_effect=lambda term, keys: keys) as model, \
                self.app.test_request_context("/?ai=1"):
            result = self.search.render_search_results("廣場", 0, None, 2)
            self.assertEqual([240, 1], [row.Books.id for row in result["entries"]])
            self.assertEqual(100, len(model.call_args.args[1]))
            late = self.search.render_search_results("廣場", 300, None, 2)
            self.assertEqual([302, 303], [row.Books.id for row in late["entries"]])
