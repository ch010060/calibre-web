"""Exercise advanced search submissions and history replay with synthetic SQLite books."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from flask import request

if __package__:
    from . import test_smart_filters as fixture
else:
    import test_smart_filters as fixture

from cps import db, search, search_history, ub


class AdvancedHistoryTest(unittest.TestCase):
    def setUp(self):
        base = fixture.SmartFiltersTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.sql, self.user = base.sql, base.user
        self.user.locale = "zh_Hant_TW"
        for model in (ub.SearchPreference, ub.SearchHistory):
            model.__table__.create(self.sql.connection())
        self.sql.commit()
        for override in (patch.object(search, "_", lambda msg, **kwargs: msg % kwargs),
                         patch.object(search, "render_title_template", self.render),
                         patch.object(search, "cover_version", return_value="1")):
            override.start()
            self.addCleanup(override.stop)
        base.app.register_blueprint(search.search)
        base.app.view_functions["search.advanced_search"] = search.advanced_search.__wrapped__
        base.app.view_functions["web.books_list"] = self.results
        base.app.add_url_rule("/book/<int:book_id>", endpoint="web.show_book")
        base.app.add_url_rule("/cover/<int:book_id>", endpoint="web.get_cover")
        self.client = base.app.test_client()

    @staticmethod
    def render(template, **values):
        return dict(ids=[entry.Books.id for entry in values["entries"]], filters=values["advanced_values"])

    @staticmethod
    def results():
        offset = int(request.args.get("offset", 0))
        return search.render_adv_search_results(search.search_snapshot(), offset, ([db.Books.id], "new"), 2)

    def submit(self, **data):
        response = self.client.post("/advsearch", data=data, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        return response.json

    def recent(self):
        return self.client.get("/ajax/search-history").json["items"]

    def only_item(self):
        items = self.recent()
        self.assertEqual(len(items), 1)
        return items[0]

    def test_tag_only_summary_preview_and_deduplication(self):
        self.assertEqual(self.submit(include_tag=["1"])["ids"], [1, 2])
        item = self.only_item()
        self.assertEqual((item["mode"], item["count"]), ("advanced", 2))
        self.assertIn("Blue", item["query"])
        preview = self.client.get("/ajax/search-history/{}/preview".format(item["id"]))
        self.assertEqual([book["id"] for book in preview.json["books"]], [1, 2])
        self.submit(book_title="Book 3")
        self.submit(include_tag=["1", "1"])
        self.assertEqual(len(self.recent()), 2)
        self.assertEqual(self.recent()[0], item)

    def test_empty_filters_are_ignored_but_zero_matches_are_recorded(self):
        self.submit(book_title="   ", author_name="", csrf_token="ignored")
        self.assertEqual(self.recent(), [])
        self.assertEqual(self.submit(book_title="No such book")["ids"], [])
        self.assertEqual(self.only_item()["count"], 0)

    def test_history_without_previews_retains_summary_and_replay(self):
        self.client.post("/ajax/search-history", json={"previews": False})
        original = self.submit(include_tag=["1"])
        item = self.only_item()
        self.assertIn("Blue", item["query"])
        self.assertEqual(self.submit(history_id=item["id"]), original)
        url = "/ajax/search-history/{}/preview".format(item["id"])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.post("/ajax/search-history", json={"previews": True})
        self.assertEqual(self.client.get(url).json["books"], [])

    def test_multiselect_order_does_not_duplicate_history(self):
        self.submit(include_serie=["2", "1"], book_title="Book")
        first = self.only_item()
        self.submit(book_title="Book", include_serie=["1", "2"])
        self.assertEqual(self.only_item()["id"], first["id"])

    def test_replay_survives_expiration_and_preserves_all_filters(self):
        original = self.submit(book_title="Book", include_tag=["1"], exclude_shelf=["2"],
                               exclude_serie=["1", "2"])
        self.assertEqual(original["ids"], [2])
        item = self.only_item()
        self.sql.query(ub.SearchSnapshot).update({"created_at": datetime.utcnow() - timedelta(days=2)})
        self.sql.commit()
        self.assertEqual(self.submit(history_id=item["id"]), original)
        self.assertEqual(self.recent(), [item])

    def test_record_after_render_only_and_never_on_refresh_or_pagination(self):
        url = self.client.post("/advsearch", data={"book_title": "Book"}).location
        self.assertEqual(self.recent(), [])
        self.assertEqual(self.client.get(url).json["ids"], [1, 2])
        self.assertEqual(self.only_item()["count"], 3)
        self.client.delete("/ajax/search-history")
        self.assertEqual(self.client.get(url + "&offset=2").json["ids"], [3])
        self.assertEqual(self.client.get(url).json["ids"], [1, 2])
        self.assertEqual(self.recent(), [])

    def test_all_modes_share_one_account_list_across_clients(self):
        self.submit(include_tag=["1"])
        advanced = self.only_item()
        with self.client.application.test_request_context("/"):
            for mode in ("keyword", "ai"):
                search_history.record(advanced["query"], mode, 0, [])
        other = self.client.application.test_client()
        items = other.get("/ajax/search-history").json["items"]
        self.assertEqual([item["mode"] for item in items], ["ai", "keyword", "advanced"])
        self.assertEqual(other.post("/advsearch", data={"history_id": items[0]["id"]}).status_code, 404)
        response = other.post("/advsearch", data={"history_id": advanced["id"]}, follow_redirects=True)
        self.assertEqual(response.json["ids"], [1, 2])
        self.assertEqual(self.recent(), [advanced, items[0], items[1]])
        other.delete("/ajax/search-history/{}".format(advanced["id"]))
        self.assertEqual(self.recent(), items[:2])
        self.assertEqual(self.client.post("/advsearch", data={"history_id": advanced["id"]}).status_code, 404)

    def test_account_and_history_preferences(self):
        self.submit(include_tag=["1"])
        item = self.only_item()
        replay = {"history_id": item["id"]}
        self.user.id = 8
        self.assertEqual(self.recent(), [])
        self.assertEqual(self.client.post("/advsearch", data=replay).status_code, 404)
        self.user.id = 7
        self.client.post("/ajax/search-history", json={"enabled": False})
        self.assertEqual(self.client.post("/advsearch", data=replay).status_code, 404)
        self.submit(book_title="Book 3")
        self.client.post("/ajax/search-history", json={"enabled": True})
        self.assertEqual(self.recent(), [item])

    def test_invalid_criteria_never_broaden_search(self):
        self.assertEqual(self.client.post("/advsearch", data={"include_tag": "999"}).status_code, 400)
        self.assertEqual(self.recent(), [])
        self.submit(exclude_tag=["1"])
        item = self.only_item()
        self.user.list_denied_tags = lambda: ["Blue", "Hidden"]
        with patch.object(search, "advanced_query") as query:
            response = self.client.post("/advsearch", data={"history_id": item["id"]})
            self.assertIn(response.status_code, (302, 303, 400))
            if response.status_code != 400:
                self.assertTrue(response.location.endswith("/advsearch"))
            query.assert_not_called()
