"""Exercise ranked searches with isolated SQLite data and a fake Meilisearch."""
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sqlalchemy import event

import test_library_query as fixture
from cps import jinjia, search_cache


def response(ids):
    return {"hits": [{"id": key} for key in ids], "estimatedTotalHits": 9999}


class VisibleSearchTest(unittest.TestCase):
    def test_probe_records_only_timings_and_result_bucket_and_restores_hooks(self):
        import gc
        from scripts.search_perf_probe import measure_search

        callbacks = gc.callbacks[:]
        original = fixture.search.render_title_template
        with patch.object(self.engine, "search", return_value=response([4, 3])), measure_search() as sample:
            self.assertEqual(self.page(), ([4, 3], 2))
        self.assertEqual(sample.pop("hits"), "1-60")
        self.assertTrue(all(isinstance(t, float) and t >= 0 for t in sample.values()))
        self.assertGreater(sample["total"], sample["keyword"])
        self.assertGreater(sample["template"], 0)
        self.assertEqual(gc.callbacks, callbacks)
        self.assertIs(fixture.search.render_title_template, original)

    def test_revision_and_keyword_share_only_connection_pool(self):
        from threading import local

        sessions = []
        cfg = SimpleNamespace(config_meilisearch_host="http://index.invalid", config_meilisearch_api_key="first")

        def fake_send(session, prepared, **kwargs):
            self.assertNotIn("Cookie", prepared.headers)
            self.assertEqual(prepared.headers["X-Meili-API-Key"], cfg.config_meilisearch_api_key)
            self.assertFalse(kwargs["allow_redirects"])
            sessions.append(session)
            session.cookies.set("private", "discard")
            reply = Mock(status_code=200)
            reply.json.return_value = dict(uid="books", primaryKey="id", createdAt="a", updatedAt=str(len(sessions)))
            return reply

        with patch.object(self.engine, "app_config", cfg), patch.object(self.engine, "_transport", local()), \
                patch.object(self.engine.requests.Session, "send", fake_send):
            self.assertEqual(self.engine._index_revision(), ("a", "1"))
            cfg.config_meilisearch_api_key = "second"
            self.engine._keyword_request("a", 0, 1, 1)
            self.assertEqual(self.engine._index_revision(), ("a", "3"))
        self.assertEqual(len(set(sessions)), 1)
        self.assertFalse(sessions[0].cookies)

    def setUp(self):
        # Share the synthetic book, series, read and permission records.
        fixture.LibraryQueryTest.setUp(self)
        self.library.config.ai_search_enabled = True
        self.library.config.config_columns_to_ignore = ""
        self.engine = fixture.search.meili
        activity = patch.object(self.engine, "_last_semantic_at", time.monotonic())
        activity.start()
        self.addCleanup(activity.stop)
        for target, name in [(self.engine, "is_enabled"), (fixture.ub, "store_combo_ids")]:
            mock = patch.object(target, name, return_value=True)
            mock.start()
            self.addCleanup(mock.stop)

    def page(self, offset=0, **params):
        with self.app.test_request_context("/", query_string=params):
            result = fixture.search.render_search_results("海", offset, None, 2)
        self.assertEqual(result["result_count"], result["pagination"].total_count)
        return [row.Books.id for row in result["entries"]], result["result_count"]

    def test_keyword_refills_before_paging_and_filters(self):
        ids = list(range(101, 161)) + [8, 4, 3, 4, 8, 2, 1]
        with patch.object(self.engine, "search", return_value=response(ids)) as request:
            self.assertEqual(self.page(), ([4, 3], 4))
            self.assertEqual(self.page(2), ([2, 1], 4))
            self.assertEqual(self.page(4), ([], 4))
            self.assertEqual(self.page(stars="5"), ([3], 1))
            self.assertEqual(self.page(read_state="read"), ([1], 1))
            self.assertEqual(self.page(quick="南川 1.5"), ([3], 1))
            self.assertEqual(request.call_count, 6)

    def test_deep_links_replay_only_the_original_visible_ranking(self):
        self.library.config.config_books_per_page = 2
        self.app.testing = True
        self.app.add_url_rule("/<data>/<sort_param>/<book_id>/<int:page>", endpoint="web.books_list",
                              view_func=fixture.web.books_list.__wrapped__)
        self.app.before_request(lambda: setattr(fixture.web.g, "user", fixture.web.current_user))
        client = self.app.test_client()
        headers = {"X-Library-Prefetch": "page", "X-Library-Restore-Order": "new"}
        self.addCleanup(search_cache.clear)

        def render(template, **context):
            return dict(ids=[row.Books.id for row in context["entries"]],
                        jump=jinjia.url_for_other_page(3), rank=context.get("rank"))

        keys = [8, 4, 3, 2, 1, 6]
        with patch.object(fixture.search, "render_title_template", render), \
                patch.object(self.engine, "search", return_value=response(keys)) as keyword, \
                patch.object(self.engine, "ai_hybrid_search", return_value=(keys, len(keys))) as hybrid, \
                patch.object(fixture.search, "_ai_rerank_ids", side_effect=lambda term, ids: ids[::-1]) as rank, \
                patch.object(fixture.search, "_apply_external_rerank", side_effect=lambda term, ids: ids), \
                patch.object(fixture.search.search_history, "consume", return_value=False) as consume:
            url = "/search/stored/1/1?query=sea"
            first = client.get(url).json
            ai = client.get(url + "&ai=1").json
            self.assertEqual((first["ids"], ai["ids"]), ([4, 3], [6, 1]))
            self.assertNotEqual(first["rank"], ai["rank"])
            self.assertIn("rank=" + ai["rank"], ai["jump"])
            self.assertEqual(client.get(ai["jump"]).json["ids"], [4])
            consume.reset_mock()
            self.assertEqual(client.get(first["jump"], headers=headers).json["ids"], [6])
            self.assertEqual(client.get(ai["jump"], headers=headers).json["ids"], [4])
            for stale in (url, first["jump"] + "&ai=1", ai["jump"] + "&quick=sea",
                          ai["jump"].replace("query=sea", "query=land")):
                self.assertEqual(client.get(stale, headers=headers).status_code, 409)
            for changed in ({"id": 8}, {"list_denied_tags": lambda: ["Hidden", "水_%"]}):
                with patch.multiple(fixture.web.current_user, **changed):
                    self.assertEqual(client.get(ai["jump"], headers=headers).status_code, 409)
            search_cache.clear()
            self.assertEqual(client.get(ai["jump"], headers=headers).status_code, 409)
            consume.assert_not_called()
            fixture.ub.store_combo_ids.assert_not_called()
            for operation in (keyword, hybrid, rank):
                operation.assert_called_once()
            refreshed = client.get(ai["jump"]).json
            self.assertEqual(refreshed["ids"], [4])
            self.assertNotEqual(refreshed["rank"], ai["rank"])
            self.assertIn("rank=" + refreshed["rank"], refreshed["jump"])

    def test_keyword_finds_visible_books_beyond_first_batch(self):
        ids = list(range(101, 1601)) + [4, 2, 1]
        with patch.object(self.engine, "search", side_effect=lambda q, o, n: response(ids[o:o+n])) as request:
            self.assertEqual(self.page(), ([4, 2], 3))
            self.assertLessEqual(request.call_count, 3)

    def test_exact_creator_appends_before_paging_and_preserves_rank(self):
        keys = [4, 1]
        with patch.object(fixture.search.creator_identity, "book_ids", return_value=frozenset([8, 4, 2, 3])), \
                patch.object(self.engine, "search", return_value=response(keys)), \
                patch.object(self.engine, "ai_hybrid_search", return_value=(keys, len(keys))), \
                patch.object(fixture.search, "_ai_rerank_ids", side_effect=lambda term, ids: ids[::-1]):
            self.assertEqual(self.page(), ([4, 1], 4))
            self.assertEqual(self.page(ai="1"), ([1, 4], 4))
            self.assertEqual(self.page(2), ([3, 2], 4))
            self.assertEqual(self.page(2, ai="1"), ([3, 2], 4))
            self.assertEqual(self.page(stars="5"), ([3], 1))

    def test_creator_sql_and_suggestions_respect_visibility(self):
        with patch.object(fixture.search.creator_identity, "book_ids", return_value=frozenset([3, 8])), \
                patch.object(self.engine, "search", return_value=None) as keyword, \
                patch.object(fixture.search, "url_for", return_value="/"), \
                self.app.test_request_context("/ajax/suggest?q=別名&limit=2"):
            result = fixture.search.render_search_results("別名", 0, None, 2)
            self.assertEqual([row.Books.id for row in result["entries"]], [3])
            self.assertTrue(result["search_degraded"])
            self.assertEqual([b["id"] for b in fixture.search.suggest.__wrapped__().json["suggestions"]], [3])
            keyword.return_value = response([1, 8])
            self.assertEqual([b["id"] for b in fixture.search.suggest.__wrapped__().json["suggestions"]], [1, 3])

    def test_merge_revision_invalidates_ranked_replay(self):
        self.addCleanup(search_cache.clear)
        with self.app.test_request_context("/"), \
                patch.object(fixture.search.creator_identity, "revision", return_value="before") as revision:
            fixture.web.g.user = fixture.web.current_user
            token = search_cache.save_ranking(fixture.search._rank_scope("alias"), [3])
            with self.app.test_request_context("/", query_string={"rank": token}):
                self.assertEqual(fixture.search.ranked_ids("alias"), [3])
                revision.return_value = "after"
                self.assertIsNone(fixture.search.ranked_ids("alias"))

    def test_default_window_uses_one_request(self):
        ids = list(range(101, 1098)) + [4, 2, 1]
        with patch.object(self.engine, "search", side_effect=lambda q, o, n: response(ids[o:o+n])) as request:
            self.assertEqual(self.page(), ([4, 2], 3))
            request.assert_called_once()

    def test_ai_filters_before_reranking_and_slices_afterwards(self):
        ids = list(range(101, 201)) + [1, 8, 2, 3, 4]
        with patch.object(self.engine, "hybrid_search",
                          side_effect=lambda q, **kwargs: response(ids[:kwargs["limit"]])), \
                patch.object(fixture.search, "_ai_rerank_ids", side_effect=lambda term, keys: keys[::-1]) as rank:
            self.assertEqual(self.page(ai="1"), ([4, 3], 4))
            self.assertEqual(self.page(2, ai="1"), ([2, 1], 4))
            rank.assert_called_with("海", [1, 2, 3, 4])

    def test_local_ai_blend_uses_each_source_once_and_hides_forbidden_hits(self):
        with patch.object(self.engine, "hybrid_search", return_value=None), \
                patch.object(self.engine, "search", return_value=response([100, 8, 2, 4])) as keyword, \
                patch.object(self.engine, "_embed", return_value=[0.1]) as embed, \
                patch.object(self.engine, "vector_search", return_value=response([8, 2, 101, 3])) as vector:
            keys, count = self.page(ai="1")
            self.assertEqual((keys[0], count), (2, 3))
            self.assertNotIn(8, keys)
            for operation in (keyword, embed, vector):
                operation.assert_called_once()

    def test_cold_model_load_gets_time_with_default_and_longer_configured_timeouts(self):
        config = SimpleNamespace(ai_embeddings_model="example", ai_embeddings_url="http://localhost:11434/api/embed")
        with patch.object(self.engine, "app_config", config), \
                patch.object(self.engine, "_same_ollama_embedder", return_value=True), \
                patch.object(self.engine.requests, "post") as post, \
                patch.object(self.engine, "hybrid_search", return_value=dict(response([1]), semanticHitCount=1)):
            post.return_value.json.return_value = {"embeddings": [[0.4]]}
            for configured, expected in [(700, 5), (9000, 9)]:
                self.engine._last_semantic_at = None
                config.ai_timeout_ms = configured
                self.assertEqual(self.page(ai="1"), ([1], 1))
                self.assertEqual(post.call_args.kwargs["timeout"], expected)
            config.ai_timeout_ms = 700
            self.assertEqual(self.engine._embed("海"), [0.4])
            self.assertEqual(post.call_args.kwargs["timeout"], 1)

    def test_cold_loopback_embedder_uses_normalized_endpoint_then_returns_to_native(self):
        config = SimpleNamespace(config_meilisearch_host="http://index", ai_semantic_ratio=90,
                                 ai_embeddings_model="example", ai_embeddings_url="http://localhost:11434/api/embed")
        settings = {"ollama": dict(source="ollama", model="example", url="http://host.docker.internal:11434/api/embed")}
        hits = dict(response([8, 4, 3]), semanticHitCount=3)
        with patch.object(self.engine, "app_config", config), \
                patch.object(self.engine.requests, "get") as get, \
                patch.object(self.engine, "_embed", return_value=[0.1]) as embed, \
                patch.object(self.engine, "hybrid_search", return_value=hits) as request:
            get.return_value.json.return_value = settings
            self.engine._last_semantic_at = None
            self.assertEqual(self.page(ai="1"), ([4, 3], 2))
            self.assertEqual(request.call_args.kwargs["vector"], [0.1])
            self.assertEqual(self.page(ai="1"), ([4, 3], 2))
            self.assertNotIn("vector", request.call_args.kwargs)
            embed.assert_called_once()
            get.assert_called_once()
            self.engine._last_semantic_at -= self.engine._IDLE_SECONDS + 1
            self.assertEqual(self.page(ai="1"), ([4, 3], 2))
            self.assertEqual(request.call_args.kwargs["vector"], [0.1])
            self.assertEqual(embed.call_count, 2)

    def test_cold_vector_rejection_falls_back_to_native_once(self):
        self.engine._last_semantic_at = None
        cold = dict(response([1]), semanticHitCount=0, processingTimeMs=1500)
        with patch.object(self.engine, "_same_ollama_embedder", return_value=True), \
                patch.object(self.engine, "hybrid_search", side_effect=[None, cold]) as request, \
                patch.object(self.engine, "_embed", return_value=[0.1]) as embed:
            self.assertEqual(self.page(ai="1"), ([1], 1))
            embed.assert_called_once()
            self.assertEqual(request.call_count, 2)
            self.assertNotIn("vector", request.call_args.kwargs)

    def test_slow_keyword_only_response_retries_with_matching_vector_before_paging(self):
        config = SimpleNamespace(config_meilisearch_host="http://index", ai_semantic_ratio=90,
                                 ai_embeddings_model="example", ai_embeddings_url="http://model/api/embed")
        settings = {"ollama": {"source": "ollama", "url": config.ai_embeddings_url, "model": "example"}}
        answers = [dict(response([2]), processingTimeMs=1523, semanticHitCount=0),
                   {"embeddings": [[0.2, 0.4]]}, dict(response([8, 3, 4]), semanticHitCount=2)]
        with patch.object(self.engine, "app_config", config), \
                patch.object(self.engine.requests, "get") as get, \
                patch.object(self.engine.requests, "post") as post:
            get.return_value.json.return_value = settings
            replies = [Mock() for _ in answers]
            for reply, answer in zip(replies, answers):
                reply.json.return_value = answer
            post.side_effect = replies
            self.assertEqual(self.page(ai="1"), ([3, 4], 2))
            get.assert_called_once()
            self.assertEqual(post.call_count, 3)
            payloads = [call.kwargs["json"] for call in post.call_args_list]
            self.assertEqual(payloads[1], {"input": "海", "model": "example"})
            self.assertNotIn("vector", payloads[0])
            self.assertEqual(payloads[2], dict(payloads[0], vector=[0.2, 0.4]))

    def test_fast_or_semantic_response_never_retries(self):
        for elapsed, count in [(18, 0), (1700, 1), (1700, None)]:
            result = dict(response([1]), processingTimeMs=elapsed, semanticHitCount=count)
            with patch.object(self.engine, "hybrid_search", return_value=result) as request, \
                    patch.object(self.engine, "_same_ollama_embedder") as check:
                self.assertEqual(self.page(ai="1"), ([1], 1))
                request.assert_called_once()
                check.assert_not_called()

    def test_slow_response_keeps_original_on_model_mismatch_or_service_failure(self):
        config = SimpleNamespace(config_meilisearch_host="http://index", ai_semantic_ratio=90,
                                 ai_embeddings_model="example", ai_embeddings_url="http://model/api/embeddings")
        original = dict(response([2]), processingTimeMs=1450, semanticHitCount=0)
        for model, url, vector, extra in [("other", config.ai_embeddings_url, [0.1], False),
                                          ("example", "http://other/api/embeddings", [0.1], False),
                                          ("example", config.ai_embeddings_url, None, True),
                                          ("example", config.ai_embeddings_url, [0.1], True)]:
            with patch.object(self.engine, "app_config", config), \
                    patch.object(self.engine.requests, "get") as get, \
                    patch.object(self.engine, "hybrid_search", side_effect=[original, None]) as request, \
                    patch.object(self.engine, "_embed", return_value=vector) as embed:
                get.return_value.json.return_value = {"ollama": dict(source="ollama", model=model, url=url)}
                self.assertEqual(self.page(ai="1"), ([2], 1))
                self.assertEqual(embed.call_count, int(extra))
                self.assertEqual(request.call_count, 1 + int(extra and bool(vector)))

    def test_empty_hybrid_results_do_not_repeat_failed_embedding(self):
        cold = dict(response([]), processingTimeMs=1500, semanticHitCount=0)
        with patch.object(self.engine, "_same_ollama_embedder", return_value=True), \
                patch.object(self.engine, "hybrid_search", return_value=cold) as request, \
                patch.object(self.engine, "_embed", return_value=None) as embed, \
                patch.object(self.engine, "search", return_value=response([2])):
            self.assertEqual(self.page(ai="1"), ([2], 1))
            embed.assert_called_once()
            request.assert_called_once()

    def test_suggestion_refill_stops_after_enough_visible_hits(self):
        ids = list(range(101, 201)) + [8, 4, 4, 3, 2] + list(range(300, 3000))
        with self.app.test_request_context("/ajax/suggest?q=abc&limit=2"), \
                patch.object(fixture.search, "url_for", return_value="/"), \
                patch.object(self.engine, "search", side_effect=lambda q, o, n: response(ids[o:o+n])) as request:
            result = fixture.search.suggest.__wrapped__().json
            self.assertEqual([row["id"] for row in result["suggestions"]], [4, 3])
            self.assertLessEqual(request.call_count, 2)

    def test_empty_index_or_unavailable_engine_uses_sql(self):
        for value in (None, response([]), response([9999, 8])):
            with patch.object(self.engine, "search", return_value=value):
                self.assertEqual(self.page(stars="5"), ([3], 1))

    def test_failure_during_refill_discards_partial_total(self):
        def fetch(term, offset, limit):
            return None if offset else response([1] + list(range(100, 99 + limit)))

        with patch.object(self.engine, "search", side_effect=fetch):
            self.assertEqual(self.page(stars="5"), ([3], 1))

    def test_suggestions_do_not_query_authors_per_book(self):
        statements = []

        def record_sql(*args):
            statements.append(args[2])

        event.listen(self.library.session.bind, "before_cursor_execute", record_sql)
        with self.app.test_request_context("/ajax/suggest?q=abc"), \
                patch.object(fixture.search, "url_for", return_value="/"), \
                patch.object(self.engine, "search", return_value=response(range(1, 9))) as request:
            result = fixture.search.suggest.__wrapped__().json
            self.assertEqual([row["id"] for row in result["suggestions"]], list(range(1, 8)))
            request.assert_called_once()
            self.assertEqual(len(statements), 3)  # Visible IDs, books and authors.
