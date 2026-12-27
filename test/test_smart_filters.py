"""Isolated search and smart shelf integration tests with synthetic books."""

import unittest
from datetime import datetime, timedelta
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask, g, session
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from werkzeug.exceptions import Conflict, NotFound

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import ai_tags, db, library_query, search, search_history, shelf, smart_filters, ub, web


class SmartFiltersTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = "synthetic"
        self.app.add_url_rule("/", endpoint="web.books_list")
        self.app.add_url_rule("/index", endpoint="web.index")
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        event.listen(engine, "connect", library_query.register_functions)
        now = datetime.utcnow()
        old = now - timedelta(days=40)
        with engine.begin() as con:
            con.execute(text("ATTACH ':memory:' AS calibre"))
            db.Base.metadata.create_all(con)
            for model in (ub.User, ub.ReadBook, ub.ArchivedBook, ub.Bookmark, ub.Shelf, ub.BookShelf,
                          ub.PersonalShelf, ub.PageFavorite, ub.SearchSnapshot, ub.AITag):
                model.__table__.create(con)
            con.execute(db.Books.__table__.insert(), [
                dict(id=i, title="Book {}".format(i), uuid=str(i), sort="B", author_sort="A",
                     pubdate=old, timestamp=old if i == 2 else now) for i in range(1, 6)])
            con.execute(db.Authors.__table__.insert(), [dict(id=i, name="A" + str(i), sort="A") for i in (1, 2)])
            con.execute(db.books_authors_link.insert(), [dict(book=i, author=1) for i in range(1, 6)] +
                        [dict(book=1, author=2)])
            con.execute(db.Tags.__table__.insert(), [dict(id=1, name="Blue"), dict(id=2, name="Hidden")])
            con.execute(db.books_tags_link.insert(), [dict(book=i, tag=1) for i in (1, 2, 4)] + [dict(book=5, tag=2)])
            con.execute(db.Series.__table__.insert(), [dict(id=i, name=str(i), sort="S") for i in (1, 2)])
            con.execute(db.books_series_link.insert(), [dict(book=1, series=i) for i in (1, 2)])
            con.execute(db.Publishers.__table__.insert(), dict(id=1, name="Studio"))
            con.execute(db.books_publishers_link.insert(), dict(book=1, publisher=1))
            con.execute(db.Ratings.__table__.insert(), dict(id=1, rating=9))
            con.execute(db.books_ratings_link.insert(), dict(book=1, rating=1))
            con.execute(db.Comments.__table__.insert(), dict(book=1, text="Sample"))
            con.execute(db.Languages.__table__.insert(), dict(id=1, lang_code="eng"))
            con.execute(db.books_languages_link.insert(), dict(book=1, lang_code=1))
            con.execute(db.Data.__table__.insert(), dict(book=1, name="A", format="CBZ", uncompressed_size=1))
            con.execute(ub.ArchivedBook.__table__.insert(), dict(user_id=7, book_id=4, is_archived=True))
            con.execute(ub.ReadBook.__table__.insert(), [dict(user_id=7, book_id=1, read_status=1),
                        dict(user_id=7, book_id=2, read_status=2), dict(user_id=8, book_id=3, read_status=1)])
            con.execute(ub.PersonalShelf.__table__.insert(), [
                dict(user_id=uid, book_id=i, later_at=old, favorite_at=now) for uid, i in [(7, 1), (8, 2)]])
            con.execute(ub.PageFavorite.__table__.insert(), [
                dict(user_id=uid, book_id=i, book_uuid=uuid, format="CBZ", name="p", page=1, revision="v", digest="d")
                for uid, i, uuid in [(7, 1, "1"), (7, 2, "previous"), (8, 3, "3")]])
            con.execute(ub.Shelf.__table__.insert(), [
                dict(id=i, name="Shelf " + str(i), user_id=uid) for i, uid in [(1, 7), (2, 7), (3, 8)]])
            con.execute(ub.BookShelf.__table__.insert(), [dict(book_id=1, shelf=i) for i in (1, 2, 3)])

        library = db.CalibreDB()
        self.sql = library.session = sessionmaker(bind=engine)()
        self.addCleanup(self.sql.close)
        library.config = SimpleNamespace(config_restricted_column=0, config_read_column=0, config_columns_to_ignore="")
        self.user = SimpleNamespace(id=7, is_authenticated=True, is_anonymous=False, role_viewer=lambda: True,
                                    filter_language=lambda: "all", list_allowed_tags=lambda: [""],
                                    list_denied_tags=lambda: ["Hidden"])
        for module in (ai_tags, db, library_query, search, search_history, shelf, smart_filters):
            user = patch.object(module, "current_user", self.user)
            user.start()
            self.addCleanup(user.stop)
        for mod, attrs in [(search, dict(calibre_db=library, config=library.config)),
                           (shelf, dict(calibre_db=library)),
                           (smart_filters, dict(calibre_db=library, config=library.config)),
                           (ub, dict(session=self.sql))]:
            p = patch.multiple(mod, **attrs)
            p.start()
            self.addCleanup(p.stop)

    def ids(self, **rules):
        return [row.id for row in smart_filters.query(rules).order_by(db.Books.id)]

    def test_advanced_parity(self):
        form = dict(author_name="A1", book_title="Book", include_serie=["1", "2"], publisher="Studio",
                    ratinghigh="4.5", ratinglow="5", publishstart="2000-01-01", comment="Sample",
                    include_extension=["CBZ"], include_language=["1"], include_shelf=["1", "2"],
                    include_tag=["1", "1"], read_status="", csrf_token="ignored")
        normalized = smart_filters.normalize({"advanced": form})
        self.assertNotIn("csrf_token", normalized["advanced"])
        self.assertEqual(smart_filters.normalize(normalized), normalized)
        self.assertEqual(smart_filters.choices(normalized)["include_tag"], [{"id": "1", "name": "Blue"}])
        self.assertEqual(search.advanced_query(normalized["advanced"]).count(), 1)
        self.assertEqual(self.ids(**normalized), [1])
        self.assertEqual(self.ids(advanced={"exclude_shelf": ["1"]}), [2, 3])
        self.assertEqual(self.ids(advanced={"read_status": "False"}), [2, 3])
        self.assertEqual(self.ids(advanced={"book_title": "Book"}), [1, 2, 3])
        self.assertIn("Blue", smart_filters.summary(normalized))

    def test_creator_conditions_resolve_at_query_time_and_keep_book_permissions(self):
        rules = smart_filters.normalize({"advanced": {"author_name": "Pen", "publisher": "Studio alias"}})
        with patch("cps.creator_identity.book_ids", side_effect=lambda name, kind: {
                ("Pen", "作者"): {1, 2, 4, 5}, ("Studio alias", "社團"): {2, 3, 4, 5}}.get((name, kind), set())):
            self.assertEqual(self.ids(**rules), [2])
            self.assertEqual(search.advanced_query(rules["advanced"]).one()[0].id, 2)
            self.assertEqual(self.ids(advanced={"author_name": "=Pen"}), [])
            self.assertEqual(self.ids(advanced={"publisher": "=Studio"}), [1])
            self.assertEqual(self.ids(advanced={"publisher": "=Stud%"}), [])
        with patch("cps.creator_identity.book_ids", return_value=set()):
            self.assertEqual(self.ids(**rules), [])

    def test_author_shelf_and_exact_original_byline(self):
        self.sql.query(db.Authors).filter_by(id=2).update({"name": "花|葉"})
        rules = smart_filters.normalize({"source": {"kind": "author", "id": 2}})
        with patch("cps.creator_identity.author_book_ids", return_value={1, 2, 4, 5}) as resolve:
            self.assertEqual(self.ids(**rules), [1, 2])
            resolve.assert_called_once_with(2)
        with patch("cps.creator_identity.author_book_ids", return_value=set()):
            self.assertEqual(self.ids(**rules), [1])
        with patch("cps.creator_identity.book_ids", return_value={1, 2}):
            self.assertEqual(self.ids(advanced={"author_name": "花,葉"}), [1, 2])
            self.assertEqual(self.ids(advanced={"author_name": "=花,葉"}), [1])
            self.assertEqual(self.ids(advanced={"author_name": "=花"}), [])

    def test_legacy_author_list_checks_the_source_before_expanding(self):
        library = smart_filters.calibre_db

        def entries(page, size, model, condition, *args):
            rows = self.sql.query(model.id).filter(library.common_filters(), condition).order_by(model.id)
            return [r.id for r in rows], None, None

        with self.app.test_request_context(), patch.object(library, "fill_indexpage", entries), \
                patch.multiple(web, calibre_db=library, config=library.config,
                               render_title_template=lambda template, **kw: kw["entries"]), \
                patch("cps.creator_identity.author_book_ids", return_value={1, 2, 4, 5}):
            g.prefetch_covers = True
            self.assertEqual(web.render_author_books(1, 2, (None, "new")), [1, 2])
            self.assertEqual(web.render_author_books(1, 99, (None, "new")), [])

    def test_book_specific_credit_overrides_raw_author_only_for_current_uuid(self):
        data = {"original": {"1": "a1"},
                "profiles": {"a2": {"kind": "作者", "name": "Writer", "terms": {"writer"}, "books": [1]}},
                "books": {"1": {"uuid": "1", "credits": [["a2", "Writer"]]},
                          "2": {"uuid": "old", "credits": [["a2", "Writer"]]}}}
        with patch("cps.creator_identity.catalog", return_value=data), \
                patch("cps.creator_identity.book_ids", return_value=set()), \
                patch("cps.creator_identity.author_book_ids", return_value=set()):
            self.assertEqual(self.ids(advanced={"author_name": "A1"}), [2, 3])
            self.assertEqual(self.ids(source={"kind": "author", "id": 1}), [2, 3])
            self.assertEqual(self.ids(advanced={"author_name": "=A1"}), [1, 2, 3])

    def test_ambiguous_alias_does_not_expand_substrings(self):
        self.sql.query(db.Authors).filter_by(id=1).update({"name": "Another Writer"})
        self.sql.query(db.Authors).filter_by(id=2).update({"name": "Writer"})
        with patch("cps.creator_identity.ambiguous", return_value=True), \
                patch("cps.creator_identity.book_ids", return_value={1}):
            self.assertEqual(self.ids(advanced={"author_name": "Writer"}), [1])
            self.assertEqual(self.ids(advanced={"author_name": "=Writer"}), [1])

    def test_quick_alias_preserves_other_keywords_and_visibility(self):
        aliases = {"alias": {1, 3, 4, 5}, "circle name": {2, 4, 5}}
        with patch("cps.creator_identity.book_ids", side_effect=lambda name, **kwargs: aliases.get(name, set())):
            self.assertEqual(self.ids(quick="Alias Blue"), [1])
            self.assertEqual(self.ids(quick="Circle Name"), [2])
            self.assertEqual(self.ids(quick="Alias", read_state="unread"), [3])

    def test_dynamic_filters(self):
        with self.app.test_request_context("/?quick=no-match"):
            session["query"] = "preserve"
            self.assertEqual(self.ids(quick="Blue", stars="4", read_state="read", added_days=2,
                                      multi_author=True, source={"kind": "author", "id": "1"}), [1])
            self.assertEqual(self.ids(read_state="reading"), [2])
            self.assertEqual(self.ids(source={"kind": "unread"}), [2, 3])
            self.assertEqual(self.ids(source={"kind": "series", "id": -1}), [2, 3])
            self.assertEqual(session["query"], "preserve")
        self.assertEqual(self.ids(favorite=True, later=True, later_days=30), [1])
        self.assertEqual(self.ids(later_days=60), [])
        self.sql.query(ub.PersonalShelf).filter_by(user_id=7).update({"later_at": None})
        self.assertEqual(self.ids(later=True), [])

    def test_account_scope(self):
        self.assertEqual(self.ids(pages_saved=True), [1])
        self.assertEqual(self.ids(source={"kind": "personal-favorite"}), [1])
        self.user.id = 8
        self.assertEqual(self.ids(favorite=True), [2])
        self.assertEqual(self.ids(pages_saved=True), [3])
        self.assertEqual(self.ids(advanced={"read_status": "True"}), [3])

    def test_private_or_invalid(self):
        self.assertEqual(smart_filters.normalize({}), {})
        for rules in ({"advanced": {"include_shelf": ["3"]}}, {"advanced": {"exclude_tag": ["2"]}},
                      {"advanced": {"custom_column_42": "1"}}, {"advanced": {"read_status": "invalid"}},
                      {"source": {"kind": "category", "id": 2}}, {"stars": "6"}, {"later": "false"},
                      {"wrong": True}, {"added_days": -2}, {"advanced": {"exclude_serie": ["999"]}}):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                smart_filters.query(rules)
        saved = smart_filters.normalize({"advanced": {"include_shelf": ["1"]}})
        self.sql.query(ub.Shelf).filter_by(id=1).update({"uuid": "replaced"})
        with self.assertRaises(ValueError):
            smart_filters.query(saved)

    def test_custom_columns(self):
        self.assertFalse(smart_filters.has_page_counts())
        self.sql.execute(db.CustomColumns.__table__.insert(), dict(id=8, name="Count", label="pages",
                                                                   datatype="int", mark_for_delete=False))
        # Use an isolated numeric column and relationship as a stand-in for Calibre's dynamic mapping.
        column = SimpleNamespace(book=db.Data.book, value=db.Data.uncompressed_size)
        with patch.dict(db.cc_classes, {8: column}), patch.object(
                type(db.Books), "custom_column_8", property(lambda cls: cls.data), create=True):
            self.assertTrue(smart_filters.has_page_counts())
            self.assertEqual(self.ids(advanced={"custom_column_8": "1"}, min_pages=1, max_pages=10), [1])
            self.assertEqual(self.ids(min_pages=2), [])

    def test_search_result_context(self):
        form = {"book_title": "Book", "include_tag": ["1"], "include_shelf": ["1", "2"]}
        with self.app.test_request_context("/?query=example"), patch.object(ub, "store_combo_ids"), \
                patch.object(search, "_", lambda msg, **kwargs: msg % kwargs), \
                patch.object(search, "render_title_template", lambda template, **kwargs: kwargs):
            result = search.render_adv_search_results(form, 0, ([db.Books.id], "new"), 10)
            self.assertEqual(result["query"], "example")
            self.assertEqual(result["result_count"], 1)
            self.assertIn("Blue", result["adv_searchterm"])
            self.assertEqual(self.ids(advanced=result["advanced_values"]), [1])
            self.assertNotIn("query", session)
            next_page = search.render_adv_search_results({"book_title": "Book"}, 1, ([db.Books.id], "new"), 1)
            self.assertEqual(next_page["result_count"], 3)
            self.assertEqual(next_page["pagination"].page, 2)
            self.assertEqual([row[0].id for row in next_page["entries"]], [2])

    def test_stale_result(self):
        self.app.add_url_rule("/advanced", endpoint="search.advanced_search_form")
        self.user.locale = "zh_Hant_TW"
        with self.app.test_request_context("/"), patch.object(search, "advanced_query") as query:
            result = search.render_adv_search_results({"exclude_tag": ["999"]})
            self.assertEqual(result.location, "/advanced")
            self.assertEqual(session["_flashes"][0][0], "warning")
            query.assert_not_called()

    def test_stale_background_search_keeps_pending_session_and_notifications(self):
        with self.app.test_request_context("/?query=example"):
            g.prefetch_page = True
            session["search_submission"] = ["pending", 0]
            self.assertEqual(search.render_adv_search_results({"exclude_tag": ["999"]}), ("", 409))
            self.assertEqual(session["search_submission"], ["pending", 0])
            self.assertNotIn("_flashes", session)

    def test_ranked_bulk_action_uses_the_active_page_not_the_latest_tab(self):
        self.addCleanup(search.search_cache.clear)
        search.config.config_books_per_page = 1
        with self.app.test_request_context("/?query=book&ai=1"):
            g.user = self.user
            rank = search.search_cache.save_ranking(search._rank_scope("book"), [3, 2])
        with self.app.test_request_context("/?query=book&ai=1&page=2&rank=" + rank, method="POST"), \
                patch.object(shelf, "config", search.config), patch.object(ub, "searched_ids", {7: [3]}), \
                patch.object(shelf, "_", lambda s, **kw: s % kw):
            g.user = self.user
            shelf.search_to_shelf.__wrapped__(1)
            self.assertEqual(sorted(row.book_id for row in self.sql.query(ub.BookShelf).filter_by(shelf=1)), [1, 2])
            search.search_cache.clear()
            with self.assertRaises(Conflict):
                shelf.search_to_shelf.__wrapped__(2)

    def test_snapshot_bulk_action(self):
        with self.app.test_request_context("/", method="POST", data={"include_tag": ["1"]}):
            first = search.advanced_search.__wrapped__().location
        with self.app.test_request_context("/", method="POST", data={"book_title": "Book 3"}):
            search.advanced_search.__wrapped__()
        with patch.object(ub, "searched_ids", {7: [3]}), patch.object(shelf, "_", lambda s, **kw: s % kw), \
                patch.object(web, "get_sort_function", return_value=([db.Books.id], "abc")):
            with self.app.test_request_context(first, method="POST"):
                shelf.search_to_shelf.__wrapped__(1)
                self.assertEqual(ub.searched_ids, {7: [3]})
                self.assertEqual(sorted(row.book_id for row in self.sql.query(ub.BookShelf).filter_by(shelf=1)),
                                 [1, 2])
            with self.app.test_request_context("/", method="POST"):
                shelf.search_to_shelf.__wrapped__(2)
                self.assertEqual(sorted(row.book_id for row in self.sql.query(ub.BookShelf).filter_by(shelf=2)),
                                 [1, 3])

    def test_snapshot(self):
        for i in range(13):
            with self.app.test_request_context("/", method="POST", data={"book_title": str(i)}):
                response = search.advanced_search.__wrapped__()
                self.assertNotIn("query", session)
                if i == 1:
                    earlier = response.location
        self.assertEqual(self.sql.query(ub.SearchSnapshot).count(), 12)
        with self.app.test_request_context(earlier):
            self.assertEqual(search.search_snapshot(), {"book_title": "1"})
            self.user.id = 8
            with self.assertRaises(NotFound):
                search.search_snapshot()
            self.user.id = 7
            self.sql.query(ub.SearchSnapshot).update({"created_at": datetime.utcnow() - timedelta(days=2)})
            with self.assertRaises(NotFound):
                search.search_snapshot()
