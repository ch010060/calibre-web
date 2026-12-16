"""Exercise speculative cover requests against an isolated SQLite library."""
from unittest import TestCase
from unittest.mock import Mock, patch

if __package__:
    from . import test_library_query as fixture
else:
    import test_library_query as fixture
from cps import jinjia, render_template, usermanagement, web


class CoverPrefetchTest(TestCase):
    def setUp(self):
        fixture.LibraryQueryTest.setUp(self)
        self.app.testing = True
        self.app.secret_key = "test-app"
        self.app.add_url_rule("/<data>/<sort_param>/<book_id>/<int:page>",
                              endpoint="web.books_list", view_func=web.books_list)
        self.app.add_url_rule("/cover/<int:book_id>/<resolution>", endpoint="web.get_cover")
        self.client = self.app.test_client()
        self.user = web.current_user
        self.user.set_view_property = Mock()
        self.library.config.config_anonbrowse = 1
        for module, name, value in (
                (usermanagement, "config", self.library.config),
                (web, "render_title_template", render_template.render_title_template),
                (render_template, "current_user", self.user),
                (jinjia, "book_last_modified", lambda book: f"rev{book.id}")):
            override = patch.object(module, name, value)
            override.start()
            self.addCleanup(override.stop)

    def prefetch(self, section="newest", page=1, order="abc"):
        headers = {"X-Library-Prefetch": "covers"}
        if order is not None:
            headers["X-Library-Restore-Order"] = order
        result = self.client.get(f"/{section}/old/1/{page}", headers=headers)
        self.assertTrue(result.cache_control.private)
        self.assertTrue(result.cache_control.no_store)
        self.user.set_view_property.assert_not_called()
        return result

    def test_author_page_respects_visibility_order_and_pending_flash(self):
        self.library.config.config_books_per_page = 2
        with self.client.session_transaction() as session:
            session["_flashes"] = [("info", "pending")]
        result = self.prefetch("author", page=2)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json, dict(account=7, collection="author", order="abc",
                                           covers=["/cover/4/sm?c=rev4", "/cover/1/sm?c=rev1"]))
        with self.client.session_transaction() as session:
            self.assertEqual(session["_flashes"], [("info", "pending")])

    def test_only_first_six_visible_covers(self):
        self.user.list_denied_tags = lambda: []
        result = self.prefetch(order="zyx")
        # Seven visible books. The archived item and the seventh match stay out.
        self.assertEqual(result.json["covers"], [f"/cover/{i}/sm?c=rev{i}" for i in (8, 6, 5, 1, 4, 2)])

    def test_reject_before_running_unsupported_queries(self):
        with patch.object(web, "render_books_list") as render:
            with patch.object(web.config, "config_read_column", 1234567):
                self.assertEqual(self.prefetch("read").status_code, 204)
                self.assertEqual(self.prefetch("unread").status_code, 204)
            for order in (None, "random", "unsupported"):
                self.assertEqual(self.prefetch(order=order).status_code, 204)
            for section in ("search", "advsearch", "discover"):
                self.assertEqual(self.prefetch(section).status_code, 204)
            self.user.is_authenticated = False
            self.user.is_anonymous = True
            self.assertEqual(self.prefetch().status_code, 204)
            render.assert_not_called()
