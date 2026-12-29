"""Exercise the library list handlers against an isolated, read-only SQLite fixture."""

import unittest
from datetime import datetime
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import db, library_query, search, ub, web


class LibraryQueryTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.add_url_rule("/", endpoint="web.books_list")
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        event.listen(engine, "connect", library_query.register_functions)
        with engine.begin() as con:
            con.execute(text("ATTACH ':memory:' AS calibre"))
            db.Base.metadata.create_all(con)
            for model in (ub.User, ub.ReadBook, ub.ArchivedBook, ub.Bookmark, ub.Downloads, ub.PersonalShelf, ub.BookShelf):
                model.__table__.create(con)
            con.execute(ub.User.__table__.insert(), dict(id=7, name="Reader"))
            names = ["海 10", "海 ２", "海 01", "海 2", "海 11", "海 12", "海 13", "海 14"]
            con.execute(db.Books.__table__.insert(), [
                dict(id=i, title=name, sort="Z", author_sort="A", series_index=idx)
                for i, (name, idx) in enumerate(zip(names, [10, 2, 1.5, 1, 3, 4, 1, 2]), 1)
            ])
            con.execute(db.Authors.__table__.insert(), dict(id=1, name="南川|澪", sort="A"))
            con.execute(db.books_authors_link.insert(), [dict(book=i, author=1) for i in range(1, 9)])
            con.execute(db.Series.__table__.insert(), [
                dict(id=1, name="City 10", sort="A"), dict(id=2, name="City 2", sort="B"),
                dict(id=3, name="Z", sort="Z")])
            con.execute(db.books_series_link.insert(), [
                dict(book=i, series=1 if i <= 4 else 2) for i in range(1, 9)] + [dict(book=3, series=3)])
            con.execute(db.Publishers.__table__.insert(), [dict(id=1, name="Été"), dict(id=2, name="A")])
            con.execute(db.books_publishers_link.insert(), [
                dict(book=i, publisher=1 if i <= 3 else 2) for i in range(1, 9)])
            con.execute(db.Tags.__table__.insert(), [dict(id=1, name="水_%"), dict(id=2, name="Hidden")])
            con.execute(db.books_tags_link.insert(), [dict(book=i, tag=1) for i in (1, 3, 5, 7, 8)] +
                        [dict(book=8, tag=2)])
            con.execute(db.Ratings.__table__.insert(), [dict(id=1, rating=6), dict(id=2, rating=10)])
            con.execute(db.books_ratings_link.insert(), [dict(book=1, rating=1), dict(book=3, rating=2)])
            con.execute(ub.ArchivedBook.__table__.insert(), dict(user_id=7, book_id=7, is_archived=True))
            con.execute(ub.ReadBook.__table__.insert(), [
                dict(user_id=7, book_id=1, read_status=1), dict(user_id=7, book_id=2, read_status=2)])
            con.execute(ub.Bookmark.__table__.insert(), [
                dict(user_id=uid, book_id=bid, format="CBZ", bookmark_key=str(key))
                for uid, bid, key in [(7, 1, 5), (7, 3, 7), (8, 4, 1), (7, 5, 0)]])
            con.execute(ub.Downloads.__table__.insert(), [
                dict(user_id=7, book_id=i) for i in (1, 1, 2, 3, 4, 5, 7, 8)])
            con.execute(ub.PersonalShelf.__table__.insert(), [
                dict(user_id=uid, book_id=i, later_at=datetime(2026, 1, i),
                     favorite_at=datetime(2026, 1, i) if i == 2 else None)
                for uid, i in [(7, 1), (7, 2), (7, 3), (7, 7), (7, 8), (8, 4)]])
            con.execute(text("PRAGMA query_only = ON"))

        self.library = db.CalibreDB()
        self.library.session = sessionmaker(bind=engine)()
        self.addCleanup(self.library.session.close)
        config = self.library.config = SimpleNamespace(config_books_per_page=10, config_restricted_column=0,
                                                       config_use_goodreads=False, config_read_column=0)
        user = SimpleNamespace(id=7, is_authenticated=True, is_anonymous=False, locale="en",
                               check_visibility=lambda *_: True,
                               role_admin=lambda: False,
                               show_detail_random=lambda: False, filter_language=lambda: "all",
                               list_denied_tags=lambda: ["Hidden"], list_allowed_tags=lambda: [""],
                               get_view_property=lambda *_: None, set_view_property=lambda *_: None)
        for mod, attr, value in [
            (web, "calibre_db", self.library), (web, "current_user", user), (web, "config", config),
            (web, "_", lambda msg, **kwargs: msg % kwargs),
            (web, "render_title_template", lambda template, **kwargs: kwargs),
            (search, "calibre_db", self.library), (search, "config", config),
            (search.smart_filters, "config", config), (search.smart_filters, "calibre_db", self.library),
            (search.smart_filters, "current_user", user), (search.search_panel, "calibre_db", self.library),
            (search, "_", lambda msg, **kwargs: msg % kwargs),
            (search, "render_title_template", lambda template, **kwargs: kwargs),
            (db, "current_user", user), (library_query, "current_user", user),
            (ub, "session", self.library.session),
        ]:
            mock = patch.object(mod, attr, value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_replaying_history_keeps_the_latest_saved_order(self):
        with patch.object(web.current_user, "get_view_property", return_value="old"), \
                patch.object(web.current_user, "set_view_property") as save:
            for url_order in ("stored", "abc"):
                with self.app.test_request_context("/", headers={"X-Library-Restore-Order": "new"}):
                    self.assertEqual(web.get_sort_function(url_order, "author")[1], "new")
            with self.app.test_request_context("/", headers={"X-Library-Restore-Order": "random"}):
                self.assertEqual(web.get_sort_function("stored", "author")[1], "old")
            save.assert_not_called()
            with self.app.test_request_context("/"):
                self.assertEqual(web.get_sort_function("abc", "author")[1], "abc")
            save.assert_called_once_with("author", "stored", "abc")

    def results(self, section="newest", sort="abc", page=1, **params):
        with self.app.test_request_context("/", query_string=params):
            ctx = web.render_books_list(section, sort, "1", page)
        return [row.Books.id for row in ctx["entries"]], ctx["pagination"].total_count

    def test_loaded_entities_do_not_override_new_permissions_or_titles(self):
        from sqlalchemy.orm.attributes import set_committed_value
        from cps import usermanagement

        # Keep old instances strongly referenced across requests like the running service.
        reader = self.library.session.query(ub.User).filter_by(id=7).one()
        original = reader.denied_tags
        set_committed_value(reader, "denied_tags", "stale")
        self.assertEqual(usermanagement.load_user("7").denied_tags, original)
        set_committed_value(reader, "denied_tags", "stale")
        self.assertEqual(usermanagement._fetch_user_by_name("Reader").denied_tags, original)
        book = self.library.session.query(db.Books).filter_by(id=1).one()
        author = book.authors[0]
        set_committed_value(book, "title", "stale")
        set_committed_value(author, "name", "stale")
        with self.app.test_request_context("/"):
            rows = web.render_books_list("newest", "new", 1, 1)["entries"]
        item = next(entry.Books for entry in rows if entry.Books.id == 1)
        self.assertEqual(item.title, "海 10")
        self.assertEqual(item.authors[0].name, "南川|澪")

    def test_hidden_random_row_skips_sampling_only_in_the_blur_library(self):
        from flask import g

        web.current_user.show_detail_random = lambda: True
        self.library.config.config_random_books = 4
        with self.app.test_request_context("/"):
            g.current_theme = 0
            classic = web.render_books_list("newest", "new", 1, 1)
            self.assertEqual(len(classic["random"]), 4)
            g.current_theme = 1
            blur = web.render_books_list("newest", "new", 1, 1)
            self.assertNotIsInstance(blur["random"], list)
            self.assertEqual([x.Books.id for x in classic["entries"]], [x.Books.id for x in blur["entries"]])

    def test_latest_rows_require_fresh_permissions_data_and_sort(self):
        from flask import g
        from cps import library_revisit as revisit

        user = web.current_user
        user.role, user.allowed_column_value, user.denied_column_value = 1, "", ""
        cfg = self.library.config
        cfg.config_calibre_uuid, cfg.config_calibre_web_title = "test", "Library"
        cfg.config_books_per_page = 4
        with patch.object(revisit, "current_user", user), patch.object(revisit, "config", cfg), \
                patch.object(revisit, "get_locale", return_value="en"), \
                patch.object(revisit, "book_last_modified", return_value="original") as cover, \
                patch.object(revisit, "cover_languages", return_value={}) as languages, \
                patch.object(revisit, "library_progress", return_value={}) as progress, \
                patch.object(revisit, "render_template", return_value="rows") as html:
            def visit(key="initial", sort="stored", url="/"):
                with self.app.test_request_context(url, headers={"X-Library-Rows": key}):
                    g.current_theme, g.user = 1, user
                    return web.render_books_list("newest", sort, 1, 1)

            initial = visit()
            self.assertIn("no-store", initial.cache_control.to_header())
            self.assertFalse(html.call_args.kwargs["reuse_rows"])
            key = initial.headers["X-Library-Rows"]
            user.show_detail_random = lambda: True
            cfg.config_random_books = 4
            self.assertEqual(visit(key, "new").headers["X-Library-Rows"], key)
            self.assertTrue(html.call_args.kwargs["reuse_rows"])
            for field, value in (("id", 8), ("role", 2), ("denied_column_value", "blocked"),
                                 ("list_denied_tags", lambda: ["Hidden", "水_%"])):
                with self.subTest(field=field), patch.object(user, field, value):
                    self.assertNotEqual(visit(key).headers["X-Library-Rows"], key)
                    self.assertFalse(html.call_args.kwargs["reuse_rows"])
            for mock, value in ((cover, "replacement"), (languages, {1: "zh"}), (progress, {1: dict(page=3)})):
                original = mock.return_value
                mock.return_value = value
                self.assertNotEqual(visit(key).headers["X-Library-Rows"], key)
                mock.return_value = original
            with patch.object(user, "get_view_property", return_value="abc"):
                self.assertEqual(visit(key)["order"], "abc")
            self.assertIn("entries", visit(key, url="/?quick=海"))
            with patch.object(user, "is_anonymous", True):
                self.assertIn("entries", visit(key))

    def assert_timing(self, response, names):
        fields = response.headers["Server-Timing"].split(", ")
        self.assertEqual([field.split(";")[0] for field in fields], names.split())
        for field in fields:
            self.assertRegex(field, r"^[a-z]+;dur=\d+\.\d{2}$")
        values = dict(field.split(";dur=") for field in fields)
        self.assertGreaterEqual(float(values["app"]), max(map(float, values.values())))

    def test_list_timing_is_scoped_to_authorized_interactive_requests(self):
        from flask import g
        from cps import library_revisit as revisit

        self.app.before_request(web.time_book_request)

        @self.app.before_request
        def signed_in():
            g.current_theme, g.user = 1, web.current_user

        self.app.add_url_rule("/<data>/new/", "web.books_list", web.books_list.__wrapped__,
                              defaults={"sort_param": "new", "book_id": 1, "page": 1})
        client = self.app.test_client()
        with patch.object(web, "render_title_template", return_value="ok"):
            response = client.get("/newest/new/")
            self.assertEqual(response.data, b"ok")
            self.assert_timing(response, "app before query render")
            self.assertNotIn("Server-Timing", client.get("/newest/new/", headers={
                "X-Library-Prefetch": "covers", "X-Library-Restore-Order": "new"}).headers)
            self.assertNotIn("Server-Timing", client.head("/newest/new/").headers)
            with patch.object(web.current_user, "is_anonymous", True):
                self.assertNotIn("Server-Timing", client.get("/newest/new/").headers)

        user = web.current_user
        user.role, user.allowed_column_value, user.denied_column_value = 1, "", ""
        cfg = self.library.config
        cfg.config_calibre_uuid, cfg.config_calibre_web_title = "test", "Library"
        with patch.object(revisit, "current_user", user), patch.object(revisit, "config", cfg), \
                patch.object(revisit, "get_locale", return_value="en"), \
                patch.object(revisit, "book_last_modified", return_value="original"), \
                patch.object(revisit, "cover_languages", return_value={}), \
                patch.object(revisit, "library_progress", return_value={}), \
                patch.object(revisit, "render_template", return_value="rows"):
            response = client.get("/newest/new/", headers={"X-Library-Rows": "untrusted"})
            self.assertTrue(response.cache_control.private and response.cache_control.no_store)
            self.assert_timing(response, "app before query rows render progress")

    def test_gallery_timing_preserves_cache_policy_and_excludes_denials(self):
        from flask import g
        from cps import ai_tags, gallery_context

        self.app.secret_key = "synthetic-test"
        self.app.add_url_rule("/", "web.index")
        self.app.add_url_rule("/fav/<book_id>/<book_format>", "web.page_favorites_api")
        self.app.before_request(web.time_book_request)
        self.app.before_request(lambda: setattr(g, "current_theme", 1))
        self.app.add_url_rule("/book/<int:book_id>", "web.show_book", web.show_book.__wrapped__)
        web.current_user.role_viewer = lambda: True
        self.library.config.config_content_thumbs_enabled = True
        self.library.config.config_use_google_drive = False
        client = self.app.test_client()
        with patch.object(self.library, "get_cc_columns", return_value=[]), \
                patch.object(web, "check_send_to_ereader", return_value=[]), \
                patch.object(web, "check_read_formats", return_value=[]), \
                patch.object(web, "_first_reader_format", return_value=None), \
                patch.object(web, "render_title_template", return_value="ok"):
            response = client.get("/book/1")
            self.assertEqual(response.data, b"ok")
            self.assert_timing(response, "app before query meta render")
            self.assertNotIn("Cache-Control", response.headers)
            denied = client.get("/book/8")
            self.assertEqual(denied.status_code, 302)
            self.assertNotIn("Server-Timing", denied.headers)
            with patch.object(web, "_first_reader_format", return_value="cbr"), \
                    patch.object(web, "check_read_formats", return_value=["cbr"]), \
                    patch.object(web, "_comic_archive_path", return_value=None), \
                    patch.object(web, "_discovery_path", return_value=None), \
                    patch.object(gallery_context, "summary", return_value={"page": 3}), \
                    patch.object(ai_tags, "gallery", return_value=[]):
                gallery = client.get("/book/1")
                self.assert_timing(gallery, "app before query meta progress tags render")
                self.assertTrue(gallery.cache_control.private and gallery.cache_control.no_store)

    def test_natural_title_order_before_pagination(self):
        self.library.config.config_books_per_page = 2
        for section in ("newest", "author"):
            self.assertEqual(self.results(section), ([3, 2], 6))
            self.assertEqual(self.results(section, page=2), ([4, 1], 6))
            self.assertEqual(self.results(section, "zyx", page=2), ([1, 4], 6))

    def test_date_ties_use_book_id_for_stable_library_pages_only(self):
        with self.app.test_request_context("/"):
            for key in ("new", "old", "pubnew", "pubold"):
                fields, _ = web.get_sort_function(key, "newest")
                self.assertIs(fields[-1], db.Books.id)
                self.assertEqual(len(web.get_sort_function(key, "search")[0]), 1)

    def test_personal_shelf_scope_filters_and_order_before_pagination(self):
        self.library.config.config_books_per_page = 2
        with patch.object(web, "render_title_template", lambda template, **kw: {
                "keys": [row.Books.id for row in kw["entries"]], "total": kw["pagination"].total_count}):
            def results(kind, sort="stored", page=1, **filters):
                with self.app.test_request_context("/", query_string=filters):
                    response = web.render_books_list("personal-" + kind, sort, "1", page)
                self.assertIn("private", response.headers["Cache-Control"])
                return response.json

            self.assertEqual(results("later"), {"keys": [3, 2], "total": 3})
            self.assertEqual(results("later", "old")["keys"], [1, 2])
            self.assertEqual(results("later", "abc", 2)["keys"], [1])
            self.assertEqual(results("later", quick="01", stars=5)["keys"], [3])
            self.assertEqual(results("favorite")["keys"], [2])
            for page, filters, expected in [(3, {}, 2), (2, {"quick": "01", "stars": "5"}, 1),
                                            (2, {"quick": "missing"}, 1)]:
                with self.app.test_request_context("/", query_string=filters):
                    response = web.render_books_list("personal-later", "abc", "1", page)
                self.assertEqual(response.status_code, 302)
                self.assertIn("private", response.headers["Cache-Control"])
                self.assertIn("page=%d" % expected, response.location)
                self.assertIn("sort_param=abc", response.location)
                for key, value in filters.items():
                    self.assertIn(key + "=" + value, response.location)
            with patch("cps.personal_shelves.reading_ids", return_value=[3, 1, 2]):
                self.assertEqual(results("reading")["keys"], [3, 1])

    def test_named_columns_and_ties(self):
        self.assertEqual(self.results(sort="seriesasc")[0], [5, 6, 4, 3, 2, 1])
        self.assertEqual(self.results("series", "seriesdesc")[0], [1, 2, 3, 4])
        self.assertEqual(self.results(sort="circleasc")[0], [4, 5, 6, 3, 2, 1])
        self.assertEqual(self.results(sort="ratingdesc")[0][:2], [3, 1])
        self.assertEqual(self.results("publisher", "abc")[0], [3, 2, 1])

    def test_keywords_across_columns_and_visibility(self):
        self.assertEqual(self.results(quick="南川,澪 海 ÉtÉ 水_%"), ([3, 1], 2))
        self.assertEqual(self.results("author", quick="city 1.5", stars=5), ([3], 1))
        self.assertEqual(self.results("author", quick="missing"), ([], 0))
        self.assertEqual(self.results(quick="%"), ([3, 1, 5], 3))
        self.assertEqual(self.results(quick="hidden"), ([], 0))
        self.assertEqual(self.results(stars=0)[1], 4)

    def test_bookmarks_never_cross_users_and_read_wins(self):
        self.assertEqual(self.results(read_state="read"), ([1], 1))
        self.assertEqual(self.results(read_state="reading"), ([3, 2], 2))
        self.assertEqual(self.results(read_state="unread"), ([4, 5, 6], 3))
        self.assertEqual(self.results(sort="readasc")[0], [4, 5, 6, 3, 2, 1])

    def test_popular_books_are_filtered_before_limit(self):
        self.library.config.config_books_per_page = 1
        self.assertEqual(self.results("hot", "hotdesc", quick="水"), ([1], 3))
        self.assertEqual(self.results("hot", "hotdesc", page=2, quick="水"), ([3], 3))

    def test_sql_search_filters_before_slice_and_loads_list_columns(self):
        self.library.config.config_columns_to_ignore = ""
        with self.app.test_request_context("/", query_string={"quick": "南川 1.5"}), \
                patch.object(ub, "store_combo_ids") as store:
            entries, count, pagination = self.library.get_search_results(
                "海", self.library.config, 0, web.get_sort_function("abc", "search"), 1,
                db.books_series_link, db.Books.id == db.books_series_link.c.book, db.Series)
            store.assert_not_called()
        self.assertEqual((count, pagination.total_count), (1, 1))
        self.assertEqual(entries[0].Books.id, 3)
        self.assertFalse(inspect(entries[0].Books).unloaded &
                         {"publishers", "authors", "series", "ratings", "data", "tags"})

    def test_author_defaults_and_persistence(self):
        with patch.object(web.current_user, "set_view_property") as setter:
            self.assertEqual(self.results("author", "stored")[0], [3, 2, 4, 1, 5, 6])
            with patch.object(web.current_user, "get_view_property", return_value="zyx"):
                self.assertEqual(self.results("author", "stored")[0], [6, 5, 1, 4, 2, 3])
                self.results("author", "zyx", quick="南川")
                setter.assert_not_called()
                self.results("author", "abc")
                setter.assert_called_once_with("author", "stored", "abc")

    def test_non_library_consumers_ignore_browser_filters(self):
        with self.app.test_request_context("/other", query_string={"quick": "missing", "stars": "5"}):
            results = web.render_books_list("newest", "abc", "1", 1)
        self.assertEqual(results["pagination"].total_count, 6)

    def test_unrated_list_preserves_filters(self):
        with self.app.test_request_context("/", query_string={"quick": "海"}):
            results = web.render_books_list("ratings", "abc", "-1", 1)
        self.assertEqual([row.Books.id for row in results["entries"]], [2, 4, 5, 6])

    def test_repeated_downloads_do_not_duplicate_pages(self):
        self.library.config.config_books_per_page = 2
        self.assertEqual(self.results("download", "abc", page=2), ([4, 1], 5))
        self.assertEqual(self.results("download", "abc", page=3), ([5], 5))

    def test_ranked_search_preserves_order_and_loads_page_tags(self):
        self.library.config.ai_search_enabled = True
        for ai in (False, True):
            with self.app.test_request_context("/", query_string={"ai": "1"} if ai else {}), \
                    patch.object(search, "meili") as engine, patch.object(ub, "store_combo_ids") as store, \
                    patch.object(search, "_ai_rerank_ids", side_effect=lambda term, ids: ids):
                engine.ai_hybrid_search.return_value = ([1, 8, 3], 3)
                engine.extract_ids.return_value = [1, 8, 3]
                result = search.render_search_results("海", 0, web.get_sort_function("abc", "search"), 5)
                self.assertTrue(result["relevance_order"])
                self.assertEqual([row.Books.id for row in result["entries"]], [1, 3])
                self.assertNotIn("tags", inspect(result["entries"][0].Books).unloaded)
                store.assert_called_once()
