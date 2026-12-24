"""Exercise the production hybrid entry point with synthetic index revisions."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from cps import search_cache as cache, search_meilisearch as engine


class SearchCacheTest(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = SimpleNamespace(
            config_meilisearch_enabled=True, config_meilisearch_host="http://index",
            config_meilisearch_index="books", config_meilisearch_api_key="",
            config_calibre_uuid="library", ai_semantic_ratio=90, ai_search_enabled=True,
            ai_embeddings_model="test", ai_embeddings_url="http://localhost/api/embed")
        self.revision = ("created", "first")
        self.ids = [3, 4, 1]
        self.search = engine.ai_hybrid_search
        self.replace("app_config", self.config)
        self.replace("_last_semantic_at", None)
        self.rev = self.replace("_index_revision", side_effect=lambda: self.revision)
        self.matches = self.replace("_same_ollama_embedder", return_value=True)
        self.embed = self.replace("_embed", return_value=[0.25, 0.5])
        self.hybrid = self.replace("hybrid_search", side_effect=lambda *a, **kw: {
            "hits": [{"id": i} for i in self.ids], "semanticHitCount": 2, "estimatedTotalHits": 50})

    def replace(self, name, *args, **kwargs):
        mock = patch.object(engine, name, *args, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def test_copy_and_exact_query_only(self):
        rows, total = self.search("blue lake")
        self.assertEqual(total, 50)
        rows.reverse()
        self.assertEqual(self.search("blue lake"), ([3, 4, 1], 50))
        self.search("blue lakes")
        self.search("not blue lake")
        self.assertEqual((self.embed.call_count, self.hybrid.call_count), (3, 3))
        stats = cache.stats()
        self.assertEqual((stats["hits"], stats["misses"], stats["size"]), (1, 3, 3))
        self.assertNotIn("lake", str(stats))
        self.assertGreaterEqual(stats["avg_ms"], 0)

    def test_paging_handles_expire_and_do_not_retain_unbounded_rankings(self):
        with patch.object(cache, "monotonic", return_value=1) as clock:
            handle = cache.save_ranking("scope", [3, 2])
            self.assertIsNone(cache.ranking("different", handle))
            self.assertIsNone(cache.save_ranking("scope", range(8193)))
            self.assertEqual(cache.ranking("scope", handle), [3, 2])
            clock.return_value = 1802
            self.assertIsNone(cache.ranking("scope", handle))

    def test_cached_candidates_still_check_current_account_and_read_filters(self):
        import test_library_query as fixture
        fixture.LibraryQueryTest.setUp(self)
        self.library.config.ai_search_enabled = True
        self.library.config.config_columns_to_ignore = ""
        self.ids = [8, 1, 3]

        def visible(**params):
            with self.app.test_request_context("/", query_string=dict(ai="1", **params)), \
                    patch.object(fixture.ub, "store_combo_ids"):
                data = fixture.search.render_search_results("river", 0, None, 60)
                return {row.Books.id for row in data["entries"]}

        self.assertEqual(visible(), {1, 3})
        self.assertEqual(visible(read_state="read"), {1})
        user = fixture.db.current_user
        with patch.object(user, "id", 8), patch.object(user, "list_denied_tags", return_value=[""]):
            self.assertEqual(visible(), {8, 1, 3})
            self.assertEqual(visible(read_state="read"), set())
        self.assertEqual(visible(), {1, 3})
        self.assertEqual(self.hybrid.call_count, 1)

    def test_unavailable_index_never_replays_old_ids(self):
        self.search("river")
        self.revision = None
        self.ids = [10]
        self.assertEqual(self.search("river")[0], [10])
        self.assertEqual(self.hybrid.call_count, 2)

    def test_failed_explicit_vector_does_not_poison_vector_cache(self):
        self.hybrid.side_effect = [None, {"semanticHitCount": 1, "hits": [{"id": 1}]}]
        self.assertEqual(self.search("river")[0], [1])
        self.assertNotIn("vector", self.hybrid.call_args.kwargs)
        self.assertEqual(cache.stats()["vector_size"], 0)

    def test_new_documents_reuse_only_the_vector(self):
        self.search("river")
        self.revision = ("created", "new")
        self.ids = [9]
        self.assertEqual(self.search("river")[0], [9])
        self.assertEqual((self.embed.call_count, self.hybrid.call_count), (1, 2))
        self.assertEqual(cache.stats()["vector_hits"], 1)
        self.revision = ("recreated", "new")
        self.search("river")
        self.assertEqual(self.embed.call_count, 2)

    def test_mismatched_embedder_uses_native_only(self):
        self.search("river")
        self.revision = ("created", "updated")
        self.matches.return_value = False
        self.search("river")
        self.assertNotIn("vector", self.hybrid.call_args.kwargs)

    def test_scope_and_settings(self):
        self.search("river")
        for name, value in (("ai_semantic_ratio", 70), ("config_calibre_uuid", "different"),
                            ("ai_embeddings_model", "other"), ("config_meilisearch_index", "second"),
                            ("config_meilisearch_api_key", "other"), ("config_meilisearch_host", "http://other")):
            setattr(self.config, name, value)
            self.search("river")
        self.assertEqual(self.hybrid.call_count, 7)
        self.assertEqual(cache.stats()["hits"], 0)

    def test_no_cache_for_keyword_degradation_or_unknown_revision(self):
        self.hybrid.side_effect = None
        self.hybrid.return_value = {"semanticHitCount": 0, "hits": [{"id": 1}]}
        for _ in range(2):
            self.search("river")
        self.assertEqual(self.hybrid.call_count, 2)
        self.assertEqual(cache.stats()["size"], 0)
        self.hybrid.return_value["semanticHitCount"] = 1
        self.revision = None
        self.search("river")
        self.search("river")
        self.assertEqual(self.hybrid.call_count, 4)

    def test_changed_during_request_and_clear_in_flight(self):
        self.rev.side_effect = [("a", "1"), ("a", "2")]
        self.search("river")
        self.assertEqual(cache.stats()["size"], 0)
        self.rev.side_effect = lambda: self.revision
        self.embed.side_effect = lambda *a, **kw: cache.clear() or [1.0]
        self.search("river")
        self.assertEqual((cache.stats()["size"], cache.stats()["vector_size"]), (0, 0))

    def test_bounded_and_expiring(self):
        with patch.object(cache, "monotonic", return_value=1) as clock:
            for i in range(257):
                self.search(str(i))
            self.assertEqual((cache.stats()["size"], cache.stats()["vector_size"]), (256, 256))
            self.search("0")
            self.assertEqual(self.hybrid.call_count, 258)
            clock.return_value = 1802
            self.assertEqual(cache.stats()["size"], 0)
            self.search("0")
            self.assertEqual((self.hybrid.call_count, self.embed.call_count), (259, 258))
            clock.return_value += 86401
            self.search("0")
            self.assertEqual(self.embed.call_count, 259)
            cache.clear()
            self.assertEqual(cache.stats()["hits"], 0)
