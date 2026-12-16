"""AI candidate recall against a private in-memory library."""
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import text

import test_library_query as fixture


class SearchRecallTest(TestCase):
    def setUp(self):
        fixture.LibraryQueryTest.setUp(self)
        self.library.config.ai_search_enabled = True
        self.library.config.config_columns_to_ignore = ""
        db = fixture.db
        with self.library.session.bind.begin() as con:
            con.execute(text("PRAGMA query_only=OFF"))
            con.execute(db.Books.__table__.insert(), [
                dict(id=i, title="Other {}".format(i), sort="Y", author_sort="A", series_index=0)
                for i in range(9, 610)])
            con.execute(db.books_authors_link.insert(), [dict(book=i, author=1) for i in range(9, 610)])
            for bid, title in [(8, "Hidden Garden"), (420, "Spring - Daylight -"),
                               (605, "星空原野紀行"), (606, "星空原野的春天")]:
                con.execute(db.Books.__table__.update().where(db.Books.id == bid).values(title=title))
            con.execute(db.Tags.__table__.insert(), [dict(id=3, name="地點:海岸"), dict(id=4, name="天氣:晴天")])
            con.execute(db.books_tags_link.insert(), [dict(book=bid, tag=tid) for bid, tid in
                        [(1, 3), (420, 3), (420, 4), (605, 3), (605, 4), (606, 3)]])
            con.execute(text("PRAGMA query_only=ON"))

    def page(self, term, ids, offset=0, limit=3, filters=""):
        search = fixture.search
        with self.app.test_request_context("/?ai=1" + filters), \
                patch.object(search.meili, "is_enabled", return_value=True), \
                patch.object(search.meili, "ai_hybrid_search", return_value=(ids, len(ids))), \
                patch.object(fixture.ub, "store_combo_ids"):
            data = search.render_search_results(term, offset, None, limit)
        return [row.Books.id for row in data["entries"]], data["result_count"]

    def test_exact_or_quoted_title_can_be_missing_or_deep(self):
        self.assertEqual(self.page("Ｓpring - Daylight -", [1, 2]), ([420, 1, 2], 3))
        self.assertEqual(self.page('Find "Daylight" in the title', list(range(9, 509)))[0][0], 420)
        self.assertEqual(self.page("「星空原野」「紀行」", [1, 2]), ([605, 1, 2], 3))
        self.assertEqual(self.page("星空原野紀行", [8, 9999]), ([605], 1))

    def test_visibility_and_list_filters_apply_before_supplementing(self):
        self.assertEqual(self.page("Hidden Garden", [1, 8]), ([1], 1))
        self.assertEqual(self.page("「星空原野」", [1], filters="&stars=3"), ([1], 1))
        self.assertEqual(self.page("「星空原野」", [1])[1], 3)
        self.assertEqual(self.page("「星空原野」", [1], filters="&read_state=read"), ([1], 1))

    def test_ambiguous_quoted_results_are_bounded(self):
        self.assertEqual(self.page("「Other」", [1])[1], 21)

    def test_disambiguate_shared_titles_before_applying_the_limit(self):
        session = self.library.session
        session.execute(text("PRAGMA query_only=OFF"))
        session.execute(fixture.db.books_tags_link.insert(), dict(book=300, tag=4))
        keys, total = self.page("「Other」 晴天", [1, 2, 3])
        self.assertEqual(keys[0], 300)
        self.assertLessEqual(total, 23)

    def test_explicit_title_and_qualified_tags(self):
        for query in ("title:星空原野", "書名：星空原野"):
            self.assertEqual(self.page(query, [1, 2]), ([605, 606, 1], 4))
        for query in ("地點:海岸 天氣:晴天", "地點：海岸 晴天"):
            self.assertEqual(self.page(query, [1] + list(range(9, 609)))[0][0], 420)

    def test_reuse_catalog_but_not_permissions(self):
        self.assertEqual(self.page("Hidden Garden", [1]), ([1], 1))
        with patch.object(fixture.db.current_user, "list_denied_tags", return_value=[""]):
            self.assertEqual(self.page("Hidden Garden", [1]), ([8, 1], 2))
        self.assertEqual(self.page("Hidden Garden", [1]), ([1], 1))

    def test_rolled_back_title_cannot_enter_catalog_cache(self):
        search = fixture.search
        session = self.library.session
        titles, _ = search._recall_catalog()
        self.assertIs(search._recall_catalog()[0], titles)
        session.execute(text("PRAGMA query_only=OFF"))
        update = fixture.db.Books.__table__.update().where(fixture.db.Books.id == 605)
        session.execute(update.values(title="New title"))
        self.assertEqual(search._recall_catalog()[0][605], "new title")
        session.rollback()
        self.assertEqual(search._recall_catalog()[0][605], titles[605])
        session.execute(update.values(title="Published"))
        session.commit()
        self.assertEqual(search._recall_catalog()[0][605], "published")

    def test_temporary_catalog_error_preserves_the_hybrid_results(self):
        with patch.object(fixture.search, "_recall_catalog", side_effect=RuntimeError):
            self.assertEqual(self.page("「星空原野」", [3, 2, 1]), ([3, 2, 1], 3))

    def test_no_incidental_or_negative_supplement(self):
        for query in ("星空原野", "「星空」", "不要「星空原野」", "without \"Daylight\"", "海岸不要星空原野"):
            with self.subTest(query=query):
                self.assertEqual(self.page(query, [1, 2]), ([1, 2], 2))

    def test_unquoted_fragment_needs_every_requested_tag(self):
        self.assertEqual(self.page("想找星空原野和晴天海岸", [1, 2]), ([605, 1, 2], 3))

    def test_tag_text_alone_is_not_a_title_fragment(self):
        session = self.library.session
        session.execute(text("PRAGMA query_only=OFF"))
        session.execute(fixture.db.Tags.__table__.insert(), dict(id=5, name="主題:星空原野"))
        session.execute(fixture.db.books_tags_link.insert(), dict(book=605, tag=5))
        self.assertEqual(self.page("想找星空原野", [1, 2]), ([1, 2], 2))

    def test_multi_tag_expansion_is_conditional_and_stable(self):
        ids = [1] + list(range(9, 609))
        keys, total = self.page("海岸 晴天", ids, limit=len(ids))
        self.assertEqual(keys[0], 420)
        self.assertEqual(total, len(ids))
        self.assertCountEqual(keys, ids)
        self.assertEqual(self.page("海岸 晴天", ids, 300)[0], keys[300:303])
        self.assertEqual(self.page("想看海岸 晴天的旅行", ids)[0][0], 1)
