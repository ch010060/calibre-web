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
            connection.execute(self.db.Languages.__table__.insert(), [
                dict(id=1, lang_code=" ZHO "), dict(id=2, lang_code="zh-Hant"), dict(id=3, lang_code="jpn")])
            connection.execute(self.db.books_languages_link.insert(), [
                dict(book=5, lang_code=1), dict(book=5, lang_code=2),
                dict(book=8, lang_code=1), dict(book=2, lang_code=3)])
            connection.execute(self.db.Tags.__table__.insert(), [
                dict(id=3, name="地點:海岸"), dict(id=4, name="天氣：晴天"),
                dict(id=5, name="季節:夏日"), dict(id=6, name="海岸線"),
                dict(id=7, name="語言:漢語"), dict(id=8, name="地點:廣場"),
            ])
            connection.execute(self.db.books_tags_link.insert(), [
                dict(book=bid, tag=tid) for bid, tids in (
                    (1, [3, 4]), (2, [4, 7]), (3, [3, 4, 5]), (4, [5, 6]), (8, [3, 4, 5]), (9, [4])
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

    def test_warm_vocabulary_matches_sql_and_excludes_hidden_and_out_of_window_tags(self):
        search = self.search
        ids = [8, 2, 5, 1, 3]
        terms = ("海岸 晴天 夏日", "天氣：晴天 中文", "海岸線夏日", "語言：漢語")
        cold = [search._ai_rerank_ids(term, ids) for term in terms]
        self.assertIsNone(search._recall_catalog(cached_only=True))
        search._recall_catalog()
        with patch.object(search, "search_tags", side_effect=AssertionError("redundant SQL")), \
                patch.object(search, "_query_tag_groups", wraps=search._query_tag_groups) as parse:
            self.assertEqual([search._ai_rerank_ids(term, ids) for term in terms], cold)
            for call in parse.call_args_list:
                self.assertTrue({"hidden", "海岸線", "廣場"}.isdisjoint(call.args[1]))
            with patch.object(fixture.db.current_user, "list_denied_tags", return_value=[""]):
                self.assertIn(8, search._ai_rerank_ids("中文", ids))
            self.assertNotIn(8, search._ai_rerank_ids("中文", ids))

    def test_uncommitted_or_stale_catalog_uses_bounded_tag_query_without_rebuilding(self):
        search = self.search
        session = self.library.session
        search._recall_catalog()
        session.execute(text("PRAGMA query_only=OFF"))
        session.execute(self.db.books_tags_link.insert(), dict(book=2, tag=8))
        with patch.object(search, "search_tags", wraps=search.search_tags) as tags:
            for i in range(2):
                if i:
                    session.commit()
                self.assertEqual(search._ai_rerank_ids("廣場", [1, 2]), [2, 1])
                self.assertIsNone(search._recall_catalog(cached_only=True))
            self.assertEqual([set(call.args[1]) for call in tags.call_args_list], [{1, 2}] * 2)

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

    def test_language_field_overrides_stale_tags_in_recall_and_both_rankers(self):
        _, labels = self.search._recall_catalog()
        self.assertEqual(labels["漢語"], {5, 8})
        self.assertEqual(labels["語言:漢語"], {5, 8})
        for term in ("中文", "中国語", "Chinese-language", "語言:漢語"):
            self.assertEqual(self.search._ai_rerank_ids(term, [8, 2, 6, 5]), [5, 2, 6])
        self.library.config.ai_rerank_enabled = True
        self.library.config.ai_rerank_url = "http://example.invalid"
        with patch.object(self.search.meili, "external_rerank", return_value=[1, 0]) as rerank:
            self.search._apply_external_rerank("中文", [8, 2, 5])
            passages = rerank.call_args.args[1]
            self.assertEqual([p.count("語言:漢語") for p in passages], [0, 1])

    def test_sql_fallback_keeps_language_search_and_visibility(self):
        self.library.config.config_columns_to_ignore = ""
        for term in ("中文", "漢語", "語言:漢語", "語言：漢語", "語言：漢"):
            rows = self.library.search_query(term, self.library.config).all()
            self.assertEqual([row[0].id for row in rows], [5])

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


class MultilingualRerankTest(TestCase):
    def setUp(self):
        fixture.LibraryQueryTest.setUp(self)
        self.rank = fixture.search._ai_rerank_ids
        db = fixture.db
        with self.library.session.bind.begin() as connection:
            connection.execute(text("PRAGMA query_only=OFF"))
            connection.execute(db.Tags.__table__.insert(), [
                dict(id=3, name="色彩:全彩"), dict(id=4, name="作品:畫冊"),
                dict(id=5, name="出版:マンガ"), dict(id=6, name="地點:Forest"),
                dict(id=7, name="季節:雨季"), dict(id=8, name="色彩:フルカラー"),
            ])
            connection.execute(db.books_tags_link.insert(), [
                dict(book=bid, tag=tid) for bid, tids in (
                    (1, [3, 4]), (2, [4, 7]), (3, [5]), (4, [6]), (5, [8]),
                    (6, [7]), (7, [3, 5]), (8, [3, 4, 5])
                ) for tid in tids
            ])
            for bid, title in ((3, "Blue Art Book"), (6, "春日畫冊旅程"), (7, "Spring Forest")):
                connection.execute(db.Books.__table__.update().where(db.Books.id == bid).values(title=title))
            connection.execute(text("PRAGMA query_only=ON"))

    def test_multilingual_tags_share_one_vote_per_concept(self):
        for term in ("全彩插畫集", "full color art book", "フルカラーイラスト集", "FULL-COLOR artbook"):
            with self.subTest(term=term):
                self.assertEqual(self.rank(term, [8, 4, 5, 2, 1]), [1, 5, 2, 4])
        self.assertEqual(self.rank("畫冊 全彩 full color フルカラー", [2, 5, 1]), [1, 2, 5])

    def test_qualified_alias_keeps_its_namespace(self):
        for term in ("作品:畫冊", "作品：畫冊", "作品:畫冊 full color"):
            with self.subTest(term=term):
                self.assertEqual(self.rank(term, [5, 1]), [1, 5])
        vocabulary = {"作品:畫冊", "出版:畫冊", "分類:art book", "畫集", "全彩"}
        groups, rest = fixture.search._query_tag_groups("出版:畫冊 分類:art book full color", vocabulary)
        self.assertEqual(groups, {frozenset([key]) for key in ("出版:畫冊", "分類:art book", "全彩")})
        self.assertEqual(rest, [])

    def test_exact_composite_label_precedes_aliases_inside_it(self):
        vocabulary = {"全彩畫冊", "全彩", "畫集", "漫畫", "blue art book"}
        for term in ("全彩畫冊", "blue art book"):
            with self.subTest(term=term):
                groups, rest = fixture.search._query_tag_groups(term + " manga", vocabulary)
                self.assertEqual(groups, {frozenset([term]), frozenset(["漫畫"])})
                self.assertEqual(rest, [])

    def test_literal_titles_survive_cross_language_aliases(self):
        for term in ('"Blue Art Book"', '「Blue Art Book」', "《Blue Art Book》", "Blue Art Book"):
            with self.subTest(term=term):
                self.assertEqual(self.rank(term, [1, 3])[0], 3)
        self.assertEqual(self.rank('找「Blue Art」全彩作品', [1, 3])[0], 3)
        self.assertEqual(self.rank('找「畫冊」的作品', [1, 6])[0], 6)
        self.assertEqual(self.rank('想找春日畫冊這本雨季作品', [2, 6])[0], 6)

    def test_filler_words_are_not_extra_metadata(self):
        self.assertEqual(self.rank("looking for art book with full color", [4, 5, 1])[0], 1)
        self.assertEqual(self.rank("for artbook", [4, 2]), [2, 4])
        self.assertEqual(self.rank("雨季 漫畫", [3, 6])[0], 6)
        self.assertEqual(self.rank("manga", [6, 3]), [3, 6])

    def test_exclusions_do_not_boost_negated_tags(self):
        ids = [3, 2, 1]
        for term in ("artbook without full color", "全彩以外的畫冊", "フルカラーを除くイラスト集"):
            with self.subTest(term=term):
                self.assertEqual(self.rank(term, ids), ids)


class MetadataBoundaryTest(TestCase):
    def setUp(self):
        fixture.LibraryQueryTest.setUp(self)
        self.rank = fixture.search._ai_rerank_ids
        db = fixture.db
        with self.library.session.bind.begin() as connection:
            connection.execute(text("PRAGMA query_only=OFF"))
            connection.execute(db.Languages.__table__.insert(), dict(id=1, lang_code="zho"))
            connection.execute(db.books_languages_link.insert(), dict(book=2, lang_code=1))
            connection.execute(db.Tags.__table__.insert(), [
                dict(id=3, name="翻譯者:單行本"), dict(id=4, name="其他:單行本"),
                dict(id=5, name="翻譯者：中文"), dict(id=6, name="語言:漢語"),
                dict(id=7, name="自訂:其他:單行本"), dict(id=8, name="季節:夏日"),
                dict(id=9, name="地點:海岸"), dict(id=10, name="色彩:全彩"),
                dict(id=11, name="作品:畫集"), dict(id=12, name="原作:ABC:DEF"),
            ])
            connection.execute(db.books_tags_link.insert(), [
                dict(book=bid, tag=tid) for bid, tids in (
                    (1, [3, 5]), (2, [4, 6]), (3, [7]), (4, [8, 9, 10, 11]), (5, [8]), (6, [12])
                ) for tid in tids
            ])
            for bid, title in ((5, "夏日海岸日記"), (6, "海岸與夏日"), (7, "夏日海岸")):
                connection.execute(db.Books.__table__.update().where(db.Books.id == bid).values(title=title))
            connection.execute(text("PRAGMA query_only=ON"))

    def test_unrelated_namespaces_do_not_supply_publication_evidence(self):
        for term in ("collected volume", "単行本", "中文", "中国語", "漢語"):
            with self.subTest(term=term):
                self.assertEqual(self.rank(term, [1, 3, 2]), [2, 1, 3])
        for term in ("翻譯者:單行本", "翻譯者：中文", "翻譯者 : 中文"):
            with self.subTest(term=term):
                self.assertEqual(self.rank(term, [2, 1]), [1, 2])
        self.assertEqual(self.rank("其他:單行本", [3, 2]), [2, 3])
        self.assertEqual(self.rank("不存在:單行本", [1, 2]), [1, 2])

    def test_colon_inside_a_label_is_not_an_extra_namespace(self):
        for term in ("原作:ABC:DEF", "ABC:DEF", "原作 ： ABC:DEF"):
            with self.subTest(term=term):
                self.assertEqual(self.rank(term, [1, 6]), [6, 1])
        self.assertEqual(self.rank("DEF", [1, 6]), [1, 6])
        self.assertEqual(self.rank("想看： 中文 單行本", [1, 2]), [2, 1])

    def test_partial_latin_matches_require_a_word_boundary(self):
        vocabulary = {"party", "catalog", "selfie", "poster art", "海岸線"}
        for term in ("cat", "elf", "art"):
            with self.subTest(term=term):
                groups, _ = fixture.search._query_tag_groups(term, vocabulary)
                self.assertEqual(groups, {frozenset(["poster art"])} if term == "art" else set())
        groups, _ = fixture.search._query_tag_groups("海岸", vocabulary)
        self.assertEqual(groups, {frozenset(["海岸線"])})

    def test_complete_tag_set_before_incidental_title_keywords(self):
        for term in ("夏日 海岸", "夏日海岸"):
            with self.subTest(term=term):
                self.assertEqual(self.rank(term, [5, 6, 4])[0], 4)
        self.assertEqual(self.rank("夏日海岸", [4, 7])[0], 7)
        self.assertEqual(self.rank("「夏日海岸」", [4, 5])[0], 5)
        self.assertEqual(self.rank("書名:夏日海岸", [4, 5])[0], 5)
        self.assertEqual(self.rank("title:夏日海岸", [4, 5])[0], 5)
