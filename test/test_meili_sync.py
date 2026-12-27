"""Synthetic SQLite catalogs and a queued HTTP service. No external calls."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from cps import library_history as history, meili_sync as sync
from cps.tasks.meilisearch_index import TaskReindexMeilisearch


class Service:
    host = "http://example.invalid"
    prefix = "/indexes/books"

    def __init__(self):
        self.docs = {}
        self.synonyms = {}
        self.tasks = {}
        self.exists = False
        self.writes = []
        self.status = "succeeded"
        self.ignored = False
        self.revision = 0
        self.offset_delta = 0
        self.on_write = None

    def request(self, method, url, **args):
        route = url[len(self.host):]
        payload = args.get("json")

        def response(data, status=200):
            return SimpleNamespace(status_code=status, json=lambda: data)

        if method != "GET":
            self.writes.append((route, payload))
            self.tasks.pop(len(self.writes), None)
            return response({"taskUid": len(self.writes)}, 202)
        if route == "/tasks":
            latest = [t for t in reversed(list(self.tasks.values())) if t.get("type") == "settingsUpdate"]
            return response({"results": latest[:1]})
        if route.startswith("/tasks/"):
            uid = int(route.rsplit("/", 1)[-1])
            if uid in self.tasks:
                return response(self.tasks[uid])
            path, body = self.writes[uid - 1]
            if self.status == "succeeded" and not self.ignored:
                self.revision += 1
                if path == "/indexes":
                    self.exists = True
                elif path.endswith("/documents"):
                    self.docs.update({doc["id"]: doc for doc in body})
                elif path.endswith("/settings/synonyms"):
                    self.synonyms = body
                elif path.endswith("/delete-batch"):
                    for key in body:
                        del self.docs[key]
                if self.on_write:
                    self.on_write()
            record = dict(uid=uid, indexUid="books", status=self.status)
            if path.endswith("/settings/synonyms"):
                record.update(type="settingsUpdate", details={"synonyms": body})
            if self.status in ("succeeded", "failed", "canceled"):
                self.tasks[uid] = record
            return response(record)
        if route == self.prefix + "/settings/embedders":
            return response({})
        if route == self.prefix:
            if not self.exists:
                return response({"code": "index_not_found"}, 404)
            return response(dict(uid="books", createdAt="now", updatedAt=self.revision, primaryKey="id"))
        if route == self.prefix + "/stats":
            return response(dict(numberOfDocuments=len(self.docs), numberOfEmbeddedDocuments=len(self.docs),
                                 isIndexing=False))
        if route == self.prefix + "/settings/synonyms":
            return response(self.synonyms.copy())
        if route == self.prefix + "/documents":
            start = args["params"]["offset"]
            page = list(self.docs.values())[start:start + args["params"]["limit"]]
            return response(dict(total=len(self.docs), offset=start + self.offset_delta, results=page))
        raise AssertionError(route)


class VectorService(Service):
    """Model missing automatic vectors, including a reset interrupted before regeneration."""

    def __init__(self):
        super().__init__()
        self.gaps = {}
        self.settings = {"ollama": {"source": "ollama"}}
        self.filter_supported = True
        self.stuck = set()
        self.vector_reads = 0

    def vector_row(self, key):
        state = dict(regenerate=self.gaps.get(key, True), embeddings=[] if key in self.gaps else [[1.0]])
        return dict(self.docs[key], _vectors={"ollama": state})

    def request(self, method, url, **args):
        def response(data, status=200):
            return SimpleNamespace(status_code=status, json=lambda: data)

        route = url[len(self.host):]
        if method == "PUT" and route.endswith("/documents"):
            assert route == self.prefix + "/documents"
            for row in args["json"]:
                assert set(row) == {"id", "_vectors"} and set(row["_vectors"]) == {"ollama"}
                key = row["id"]
                assert key in self.gaps
                value = row["_vectors"]["ollama"]
                if value is None:
                    self.gaps[key] = False
                elif key not in self.stuck and not self.gaps[key] and value == {"regenerate": True}:
                    del self.gaps[key]
            self.revision += 1
            if self.on_write:
                self.on_write()
            self.writes.append((route, args["json"]))
            return response({"taskUid": 10001})
        if route == "/tasks/10001":
            return response(dict(uid=10001, indexUid="books", status="succeeded"))
        if route == self.prefix + "/settings/embedders":
            return response(self.settings)
        if route == self.prefix + "/stats":
            return response(dict(numberOfDocuments=len(self.docs), isIndexing=False,
                                 numberOfEmbeddedDocuments=len(self.docs) - len(self.gaps)))
        params = args.get("params", {})
        if params.get("retrieveVectors") == "true":
            self.vector_reads += 1
            if route.startswith(self.prefix + "/documents/"):
                return response(self.vector_row(int(route.rsplit("/", 1)[-1])))
            if "filter" in params:
                assert params["filter"] == "_vectors.ollama NOT EXISTS"
                if not self.filter_supported:
                    return response({}, 400)
            keys = list(self.gaps if "filter" in params else self.docs)
            start = params["offset"]
            return response(dict(total=len(keys), offset=start,
                                 results=[self.vector_row(k) for k in keys[start:start + params["limit"]]]))
        return super().request(method, url, **args)


class MeiliSyncTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.app = self.root / "app.db"
        self.path = self.root / "metadata.db"
        with closing(sqlite3.connect(self.app)) as db, db:
            db.execute("CREATE TABLE settings(config_calibre_dir, config_calibre_uuid)")
            db.execute("INSERT INTO settings VALUES (?, 'demo')", (str(self.root),))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE library_id(uuid);
                INSERT INTO library_id VALUES ('demo');
                CREATE TABLE books(id INTEGER PRIMARY KEY, title);
                CREATE TABLE comments(book, text);
                CREATE TABLE languages(id INTEGER PRIMARY KEY, lang_code);
                CREATE TABLE books_languages_link(book, lang_code);
                INSERT INTO comments VALUES (1, 'sample');
            """)
            for table, field in (("authors", "author"), ("tags", "tag"), ("publishers", "publisher"),
                                 ("series", "series")):
                db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, name)")
                db.execute(f"CREATE TABLE books_{table}_link(book, {field})")
                db.execute(f"INSERT INTO {table} VALUES (1, 'first')")
                db.execute(f"INSERT INTO books_{table}_link VALUES (1, 1)")
            db.executemany("INSERT INTO books VALUES (?, 'test')", [(n,) for n in range(1, 12)])
        self.service = Service()
        cfg = SimpleNamespace(config_calibre_dir=str(self.root), config_calibre_uuid="demo",
                              config_meilisearch_host=self.service.host, config_meilisearch_api_key=None,
                              config_meilisearch_index="books", config_use_google_drive=False)
        for obj, name, value in ((sync, "config", cfg), (sync.meili_alias_sync, "config", cfg),
                                 (sync.ub, "app_DB_path", str(self.app)),
                                 (sync.meili, "is_enabled", lambda: True), (sync.meili, "requests", self.service)):
            mock = patch.object(obj, name, value)
            mock.start()
            self.addCleanup(mock.stop)

    def sql(self, statement):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(statement)

    def vectors(self):
        sync.config.ai_search_enabled = True
        service = VectorService()
        sync.meili.requests = service
        sync.reconcile("sync")
        self.assertEqual(service.vector_reads, 0)
        service.writes.clear()
        return service

    def test_daily_repairs_only_empty_vectors_then_skips(self):
        service = self.vectors()
        service.gaps = dict.fromkeys(range(1, 6), True)
        prev = dict(service.docs)
        with patch.object(sync, "_CHUNK", 3):
            data, plan = sync.reconcile()
            self.assertEqual((data["vector_status"], data["embedded"], data["vector_missing"]), ("missing", 6, 5))
            self.assertFalse(service.writes)
            result, _ = sync.reconcile("sync", plan)
        self.assertEqual((result["vector_status"], result["embedded"], result["repaired"]), ("ok", 11, 5))
        self.assertEqual((result["uploaded"], result["removed"]), (0, 0))
        self.assertEqual(prev, service.docs)
        self.assertEqual(2, len(service.writes))
        service.writes.clear()
        self.assertEqual(sync.reconcile("sync")[0]["repaired"], 0)
        self.assertFalse(service.writes)

    def test_ollama_preflight_only_for_changed_aliases(self):
        service = self.vectors()
        service.settings["ollama"].update(url="http://example.invalid/api/embeddings", model="mock")
        sync.config.ai_embeddings_url = service.settings["ollama"]["url"]
        sync.config.ai_embeddings_model = "mock"
        service.synonyms = {"custom": ["manual"]}
        with patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"new": ["one"]}), \
                patch.object(sync.meili, "_embed", return_value=None) as probe:
            _, plan = sync.reconcile()
            probe.assert_not_called()
            with self.assertRaisesRegex(sync.MaintenanceError, "alias_offline"):
                sync.reconcile("sync", plan)
            self.assertFalse(service.writes)
            probe.return_value = [1.0]
            sync.reconcile("sync")
            probe.reset_mock()
            probe.return_value = None
            sync.reconcile("sync")
            probe.assert_not_called()
            self.assertEqual(len(service.writes), 1)
            self.assertEqual(service.synonyms, {"custom": ["manual"], "new": ["one"]})

    def test_alias_acknowledged_then_local_commit_interrupted(self):
        sync.reconcile("sync")
        service = self.service
        service.synonyms = {"hand": ["manual"]}
        service.writes.clear()
        with patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"auto": ["one"]}):
            with patch.object(sync.meili_alias_sync, "_finish", side_effect=sqlite3.OperationalError):
                with self.assertRaisesRegex(sync.MaintenanceError, "alias_pending"):
                    sync.reconcile("sync")
            data, plan = sync.reconcile()
            self.assertEqual((data["aliases_recoverable"], data["aliases_changed"]), (1, 0))
            self.assertEqual(sync.reconcile("sync", plan)[0]["aliases_updated"], 0)
            self.assertEqual(len(service.writes), 1)
            self.assertEqual(sync.reconcile()[0]["aliases_recoverable"], 0)
        self.assertEqual(sync.reconcile("sync")[0]["aliases_updated"], 1)
        self.assertEqual(service.synonyms, {"hand": ["manual"]})

    def test_alias_lost_uid_requires_matching_task_payload(self):
        sync.reconcile("sync")
        service = self.service
        service.writes.clear()
        save = sync.meili_alias_sync._save

        def interrupt(*args):
            if args[-1] and args[-1]["uid"] is not None:
                raise sqlite3.OperationalError
            save(*args)

        with patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"auto": ["one"]}), \
                patch.object(sync.meili_alias_sync, "_save", side_effect=interrupt):
            with self.assertRaisesRegex(sync.MaintenanceError, "alias_pending"):
                sync.reconcile("sync")
        task = sync._Index().request("GET", "/tasks/1")
        task["details"]["synonyms"] = {"other": ["manual"]}
        self.assertEqual(sync.reconcile()[0]["aliases_changed"], 0)
        task["details"]["synonyms"] = service.synonyms
        self.assertEqual(sync.reconcile("sync")[0]["aliases_updated"], 1)
        self.assertEqual(service.synonyms, {})

    def test_alias_timeout_rechecks_task_and_respects_manual_changes(self):
        sync.reconcile("sync")
        service = self.service
        service.writes.clear()
        service.status = "processing"
        with patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"auto": ["one"]}):
            with patch.object(sync.time, "monotonic", side_effect=[0, 610]):
                with self.assertRaisesRegex(sync.MaintenanceError, "alias_pending"):
                    sync.reconcile("sync")
            with self.assertRaisesRegex(sync.MaintenanceError, "alias_pending"):
                sync.reconcile("sync")
            service.status = "succeeded"
            sync._Index().request("GET", "/tasks/1")
            service.synonyms = {"auto": ["manual"]}
            sync.reconcile("sync")
        sync.reconcile("sync")
        self.assertEqual(service.synonyms, {"auto": ["manual"]})
        self.assertEqual(len(service.writes), 1)

    def test_alias_failure_does_not_submit_rollback(self):
        sync.reconcile("sync")
        service = self.service
        service.writes.clear()
        service.synonyms = {"old": ["manual"]}
        service.status = "failed"
        with patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"auto": ["one"]}):
            with self.assertRaisesRegex(sync.MaintenanceError, "task"):
                sync.reconcile("sync")
            self.assertEqual(len(service.writes), 1)
            self.assertEqual(service.synonyms, {"old": ["manual"]})
            service.status = "succeeded"
            self.assertEqual(sync.reconcile("sync")[0]["aliases_updated"], 1)

    def test_alias_update_must_preserve_vector_coverage(self):
        service = self.vectors()
        service.settings["ollama"].update(url="http://example.invalid/api/embeddings", model="mock")
        sync.config.ai_embeddings_url = service.settings["ollama"]["url"]
        sync.config.ai_embeddings_model = "mock"
        with patch.object(sync.meili, "_embed", return_value=[1.0]), \
                patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"auto": ["one"]}):
            service.on_write = lambda: service.gaps.update({1: True})
            with self.assertRaisesRegex(sync.MaintenanceError, "alias_verify"):
                sync.reconcile("sync")
            self.assertEqual(len(service.writes), 1)
            service.on_write = None
            result, _ = sync.reconcile("sync")
            self.assertEqual((result["repaired"], result["aliases_updated"]), (1, 0))

    def test_aliases_created_from_tags_then_pruned_only_when_owned(self):
        self.sql("UPDATE tags SET name='分類:漫畫'")
        data, plan = sync.reconcile()
        self.assertEqual(data["aliases_changed"], 2)
        self.assertFalse(self.service.writes)
        self.assertEqual(len(list(self.root.iterdir())), 2)
        result, _ = sync.reconcile("sync", plan)
        self.assertEqual((result["aliases_changed"], result["aliases_updated"]), (0, 2))
        self.assertEqual(self.service.synonyms, {"マンガ": ["漫畫"], "manga": ["漫畫"]})
        self.service.synonyms["manga"].append("manual")
        self.service.synonyms["other"] = ["second", "first"]
        self.sql("UPDATE tags SET name='first'")
        data, plan = sync.reconcile()
        self.assertEqual(data["aliases_changed"], 1)
        self.assertEqual(sync.reconcile("rebuild", plan)[0]["aliases_updated"], 1)
        self.assertEqual(self.service.synonyms, {"manga": ["漫畫", "manual"], "other": ["second", "first"]})

    def test_alias_only_sync_preserves_manual_keys_and_avoids_redundant_writes(self):
        sync.reconcile("sync")
        service = self.service
        service.writes.clear()
        service.synonyms = {"ＭＡＮＧＡ": ["custom"], "manual": ["same"], "other": ["z", "a"]}
        with patch.object(sync.meili_alias_sync, "active_synonyms",
                          return_value={"manga": ["漫畫"], "manual": ["same"], "new": ["target"]}):
            data, plan = sync.reconcile()
            self.assertEqual((data["aliases_changed"], data["changed"], data["missing"]), (1, 0, 0))
            self.assertFalse(service.writes)
            service.synonyms["other"].reverse()
            result, _ = sync.reconcile("sync", plan)
            self.assertEqual((result["aliases_updated"], result["uploaded"]), (1, 0))
            self.assertEqual(service.writes, [("/indexes/books/settings/synonyms", {
                "ＭＡＮＧＡ": ["custom"], "manual": ["same"], "other": ["a", "z"], "new": ["target"]})])
            service.writes.clear()
            self.assertEqual(sync.reconcile("sync")[0]["aliases_updated"], 0)
            self.assertFalse(service.writes)
        self.assertEqual(sync.reconcile("sync")[0]["aliases_updated"], 1)
        self.assertEqual(service.synonyms, {"ＭＡＮＧＡ": ["custom"], "manual": ["same"], "other": ["a", "z"]})

    def test_alias_manual_partial_edit_releases_ownership(self):
        with patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"key": ["first", "second"]}):
            sync.reconcile("sync")
            self.service.synonyms["key"] = ["first"]
            self.service.writes.clear()
            self.assertEqual(sync.reconcile("sync")[0]["aliases_updated"], 0)
            self.assertFalse(self.service.writes)
        self.service.synonyms["key"] = ["second", "first"]
        self.assertEqual(sync.reconcile("sync")[0]["aliases_updated"], 0)
        self.assertFalse(self.service.writes)

    def test_alias_ownership_does_not_transfer_to_recreated_index(self):
        with patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"key": ["target"]}):
            sync.reconcile("sync")
        self.service.writes.clear()
        client = sync._Index()
        with self.assertRaisesRegex(sync.MaintenanceError, "ownership"):
            sync.meili_alias_sync.preview(client, client.identity(), self.app, "another", {})
        with patch.object(sync._Index, "identity", return_value=("recreated", 1)):
            self.assertEqual(sync.reconcile("sync")[0]["aliases_updated"], 0)
        self.assertEqual(self.service.synonyms, {"key": ["target"]})
        self.assertFalse(self.service.writes)

    def test_alias_approval_and_concurrent_settings_change(self):
        sync.reconcile("sync")
        self.sql("UPDATE tags SET name='分類:漫畫'")
        service = self.service
        service.writes.clear()
        _, plan = sync.reconcile()
        service.synonyms["manual"] = ["target"]
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync", plan)
        self.assertFalse(service.writes)
        service.on_write = lambda: service.synonyms.update(extra=["manual"])
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync")
        self.assertEqual([path for path, body in service.writes], ["/indexes/books/documents"])
        self.assertEqual(service.synonyms["extra"], ["manual"])

    def test_alias_verification_and_vector_repair_isolation(self):
        service = self.vectors()
        service.settings["ollama"].update(url="http://example.invalid/api/embeddings", model="mock")
        sync.config.ai_embeddings_url = service.settings["ollama"]["url"]
        sync.config.ai_embeddings_model = "mock"
        service.gaps = {1: True}
        with patch.object(sync.meili, "_embed", return_value=[1.0]), \
                patch.object(sync.meili_alias_sync, "active_synonyms", return_value={"key": ["target"]}):
            data, plan = sync.reconcile()
            result, _ = sync.reconcile("repair", plan)
            self.assertEqual((result["repaired"], result["aliases_changed"], result["aliases_updated"]), (1, 1, 0))
            self.assertFalse(service.synonyms)
            service.ignored = True
            with self.assertRaisesRegex(sync.MaintenanceError, "verify"):
                sync.reconcile("sync")
            service.ignored = False
            service.gaps = {2: True}
            result, _ = sync.reconcile("sync")
            self.assertEqual((result["repaired"], result["aliases_updated"]), (1, 1))
            self.assertEqual(service.synonyms, {"key": ["target"]})

    def test_repair_requires_fresh_plan_and_preserves_non_targets(self):
        service = self.vectors()
        service.docs[80] = dict(id=80, title="unrelated")
        self.sql("DELETE FROM books WHERE id=11")
        self.sql("UPDATE books SET title='pending' WHERE id=1")
        service.gaps = {1: True, 2: True, 11: True, 80: True}
        service.filter_supported = False
        data, plan = sync.reconcile()
        self.assertEqual((data["embedded"], data["vector_missing"], data["vector_repairable"]), (8, 2, 1))
        with self.assertRaisesRegex(sync.MaintenanceError, "confirmation"):
            sync.reconcile("repair")
        service.gaps[2] = False
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("repair", plan)
        self.assertFalse(service.writes)
        data, _ = sync.reconcile("repair", sync.reconcile()[1])
        self.assertEqual((data["changed"], data["stale"], data["unknown"]), (1, 1, 1))
        self.assertEqual((data["vector_status"], data["repaired"], data["vector_missing"]), ("missing", 1, 1))
        self.assertEqual(set(service.gaps), {1, 11, 80})
        self.assertEqual(len(service.writes), 1)

    def test_interrupted_vector_reset_and_retry(self):
        service = self.vectors()
        service.gaps[1] = True
        service.on_write = lambda: self.sql("UPDATE books SET title='changed' WHERE id=2")
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync")
        self.assertEqual(service.gaps, {1: False})
        service.on_write = None
        self.assertEqual(sync.reconcile("sync")[0]["repaired"], 1)
        self.assertFalse(service.gaps)

    def test_vector_changes_during_reset_stop_followup_write(self):
        service = self.vectors()
        service.gaps[1] = True
        service.on_write = lambda: service.gaps.clear()
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync")
        self.assertEqual(len(service.writes), 1)

    def test_no_false_success_when_service_ignores_vector_update(self):
        service = self.vectors()
        service.gaps = {2: True, 3: True}
        service.stuck.add(3)
        data, _ = sync.reconcile("sync")
        self.assertEqual((data["vector_status"], data["repaired"], data["vector_missing"]), ("missing", 1, 1))

    def test_disabled_or_ambiguous_embedder_never_writes_vectors(self):
        service = self.vectors()
        service.gaps[1] = True
        for settings in ({}, {"ollama": {"source": "userProvided"}},
                         {"other": {}, "ollama": {"source": "ollama"}}):
            service.settings = settings
            result, _ = sync.reconcile("sync")
            self.assertIsNone(result["vector_missing"])
            self.assertEqual(result["vector_status"], "unavailable")
        sync.config.ai_search_enabled = False
        self.assertEqual(sync.reconcile("sync")[0]["vector_status"], "disabled")
        self.assertFalse(service.writes)

    def test_create_scan_idempotent_update_remove(self):
        data, plan = sync.reconcile()
        self.assertEqual(data["missing"], 11)
        self.assertFalse(self.service.writes)
        self.assertEqual(len(list(self.root.iterdir())), 2)
        data, _ = sync.reconcile("sync", plan)
        self.assertEqual((data["uploaded"], data["indexed"], data["embedded"]), (11, 11, 11))
        self.assertEqual([p for p, _ in self.service.writes], ["/indexes", "/indexes/books/settings",
                                                               "/indexes/books/documents"])
        self.assertEqual(self.service.docs[1]["publisher"], ["first"])
        self.service.writes.clear()
        self.assertEqual(sync.reconcile("sync")[0]["uploaded"], 0)
        self.assertFalse(self.service.writes)
        self.sql("UPDATE authors SET name='example'")
        self.sql("DELETE FROM books WHERE id=11")
        self.sql("INSERT INTO books VALUES (12, 'new')")
        data, _ = sync.reconcile("sync")
        self.assertEqual((data["uploaded"], data["removed"]), (2, 1))
        self.assertEqual(self.service.docs[1]["authors"], ["example"])
        self.assertNotIn(11, self.service.docs)
        self.assertIn(11, history.known_ids(self.app, "demo"))
        self.assertFalse(history.known_ids(self.app, "other"))

    def test_bulk_preview_survives_routine_sync_and_preserves_unknown(self):
        sync.reconcile("sync")
        self.sql("DELETE FROM books WHERE id>3")
        self.service.docs[30] = {"id": 30, "title": "untracked"}
        self.service.writes.clear()
        data, _ = sync.reconcile("sync")
        self.assertTrue(data["needs_confirmation"])
        self.assertFalse(self.service.writes)
        data, plan = sync.reconcile()
        self.assertEqual((data["stale"], data["unknown"]), (8, 1))
        data, _ = sync.reconcile("sync", plan)
        self.assertEqual((data["removed"], data["unknown"]), (8, 1))
        self.assertEqual(set(self.service.docs), {1, 2, 3, 30})
        self.assertEqual(sync.reconcile()[0]["stale"], 0)

    def test_language_projection_preserves_index_and_aliases_without_writes(self):
        self.sql("INSERT INTO languages VALUES (1,' ZHO '),(2,'zh-Hant'),(3,'jpn')")
        self.sql("INSERT INTO books_languages_link VALUES (1,1),(1,2),(2,3)")
        self.sql("INSERT INTO tags VALUES (2,'語言:漢語'),(3,'雪')")
        self.sql("INSERT INTO books_tags_link VALUES (1,2),(1,3)")
        with closing(sqlite3.connect(self.path)) as con:
            legacy = sync._documents(con, "main", legacy=True)
        sync.reconcile("sync")
        self.assertEqual(self.service.docs, legacy)
        self.service.writes.clear()
        self.sql("DELETE FROM books_tags_link WHERE tag=2")
        result, _ = sync.reconcile("sync")
        self.assertEqual((result["changed"], result["uploaded"], result["aliases_changed"]), (0, 0, 0))
        self.assertFalse(self.service.writes)
        self.assertEqual(self.service.docs, legacy)
        self.sql("UPDATE books_languages_link SET book=2 WHERE book=1")
        self.assertEqual(sync.reconcile()[0]["changed"], 2)

    def test_unsigned_authors_are_omitted_without_changing_other_fields_or_losing_snapshot_matches(self):
        self.sql("UPDATE authors SET name='Unknown'")
        self.sql("UPDATE books SET title='Unknown' WHERE id=1")
        self.sql("INSERT INTO authors VALUES (2,'Unknown Artist'),(3,'unknown')")
        self.sql("INSERT INTO books_authors_link VALUES (2,1),(2,2),(2,3)")
        self.sql("INSERT INTO languages VALUES (1,'chi')")
        self.sql("INSERT INTO books_languages_link VALUES (1,1)")
        with closing(sqlite3.connect(self.path)) as con:
            docs = sync._documents(con, "main")
            fingerprints = sync._snapshot_digests(con, {1})[1]
            legacy = sync._documents(con, "main", legacy=True)[1]
        self.assertEqual((docs[1]["authors"], docs[1]["title"], docs[1]["publisher"]), ([], "Unknown", ["first"]))
        self.assertEqual(docs[2]["authors"], ["Unknown Artist", "unknown"])
        for doc in (legacy, dict(docs[1], authors=["Unknown"]), docs[1]):
            self.assertIn(sync._document_digest(doc), fingerprints)

    def test_snapshot_recognizes_exact_legacy_and_projected_versions(self):
        self.sql("INSERT INTO languages VALUES (1,'chi')")
        self.sql("INSERT INTO books_languages_link VALUES (1,1)")
        with closing(sqlite3.connect(self.path)) as con:
            fingerprints = sync._snapshot_digests(con, {1, 99})
            self.assertEqual(set(fingerprints), {1})
            self.assertEqual(len(fingerprints[1]), 2)
            for legacy in (True, False):
                doc = sync._documents(con, "main", legacy=legacy)[1]
                self.assertIn(sync._document_digest(doc), fingerprints[1])
                self.assertNotIn(sync._document_digest(dict(doc, title="unrelated")), fingerprints[1])

    def test_backup_requires_matching_uuid_and_content(self):
        folder = self.root / ".calibre-web-backups" / "synthetic"
        folder.mkdir(parents=True)
        (folder / "app.db").touch()
        (folder / "metadata.db").write_bytes(self.path.read_bytes())
        self.service.exists = True
        self.service.docs = sync._catalog(self.app, self.path, "demo")[1]
        self.service.docs[11]["title"] = "different"
        self.sql("DELETE FROM books WHERE id>9")
        data, _ = sync.reconcile()
        self.assertEqual((data["stale"], data["unknown"]), (1, 1))
        self.assertEqual(len(history.known_ids(self.app, "demo")), 11)
        with closing(sqlite3.connect(folder / "metadata.db")) as db, db:
            db.execute("UPDATE library_id SET uuid='other'")
        self.assertEqual(sync.reconcile()[0]["stale"], 0)
        self.assertFalse(history.known_ids(self.app, "demo"))

    def test_rebuild_and_changed_plan(self):
        sync.reconcile("sync")
        _, plan = sync.reconcile()
        self.service.writes.clear()
        with self.assertRaisesRegex(sync.MaintenanceError, "confirmation"):
            sync.reconcile("rebuild")
        self.sql("UPDATE books SET title='new' WHERE id=1")
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync", plan)
        self.assertFalse(self.service.writes)
        result, _ = sync.reconcile("rebuild", sync.reconcile()[1])
        self.assertEqual(result["uploaded"], 11)
        self.assertEqual([p for p, _ in self.service.writes], ["/indexes/books/documents"])

    def test_fail_closed(self):
        self.service.exists = True
        self.service.docs[1] = {"id": 1}
        with self.assertRaisesRegex(sync.MaintenanceError, "ownership"):
            sync.reconcile("sync")
        self.service.offset_delta = 1
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync")
        self.sql("DELETE FROM books")
        with self.assertRaisesRegex(sync.MaintenanceError, "empty"):
            sync.reconcile("sync")
        self.sql("UPDATE library_id SET uuid='other'")
        with self.assertRaisesRegex(sync.MaintenanceError, "library"):
            sync.reconcile("sync")
        self.assertFalse(self.service.writes)

    def test_queued_worker_failure_and_ignored_upload(self):
        self.service.status = "failed"
        events = []
        task = TaskReindexMeilisearch(on_finish=lambda result, plan: events.append((result, plan)))
        task.run(None)
        self.assertEqual(events, [({"error": "task"}, None)])
        self.assertTrue(task.error)
        self.service.exists = self.service.ignored = True
        self.service.status = "succeeded"
        with self.assertRaisesRegex(sync.MaintenanceError, "verify"):
            sync.reconcile("sync")

    def test_source_changed_during_upload(self):
        sync.reconcile("sync")
        self.sql("DELETE FROM books WHERE id=11")
        self.sql("UPDATE tags SET name='changed'")
        self.service.on_write = lambda: self.sql("INSERT INTO books VALUES(11, 'returned')")
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync")
        self.assertIn(11, self.service.docs)

    def test_repeated_edit_during_upload_can_resume(self):
        sync.reconcile("sync")
        self.sql("UPDATE books SET title='intermediate' WHERE id=1")
        self.service.on_write = lambda: self.sql("UPDATE books SET title='final' WHERE id=1")
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync")
        self.assertEqual(self.service.docs[1]["title"], "intermediate")
        self.service.on_write = None
        self.assertEqual(sync.reconcile()[0]["changed"], 1)
        self.assertEqual(sync.reconcile("sync")[0]["uploaded"], 1)
        self.assertEqual(self.service.docs[1]["title"], "final")
        self.assertEqual(sync.reconcile("sync")[0]["uploaded"], 0)

    def test_interrupted_batch_never_authorizes_auto_deletion(self):
        sync.reconcile("sync")
        self.sql("UPDATE books SET title='intermediate' WHERE id=11")
        self.service.on_write = lambda: self.sql("DELETE FROM books WHERE id=11")
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync")
        self.service.on_write = None
        for _ in range(2):
            self.assertTrue(sync.reconcile("sync")[0]["needs_confirmation"])
            self.assertIn(11, self.service.docs)
        self.assertEqual(sync.reconcile("sync", sync.reconcile()[1])[0]["removed"], 1)

    def test_chunked_upload_and_scan(self):
        with patch.object(sync, "_CHUNK", 4):
            self.assertEqual(sync.reconcile("sync")[0]["indexed"], 11)
            self.assertEqual(sync.reconcile()[0]["missing"], 0)
            self.assertEqual([len(rows) for path, rows in self.service.writes if path.endswith("/documents")],
                             [4, 4, 3])

    def test_remote_changed_after_preview(self):
        sync.reconcile("sync")
        self.sql("DELETE FROM books WHERE id>3")
        _, plan = sync.reconcile()
        self.service.writes.clear()
        self.service.docs[11]["title"] = "unknown source"
        with self.assertRaisesRegex(sync.MaintenanceError, "changed"):
            sync.reconcile("sync", plan)
        self.assertFalse(self.service.writes)
        data, _ = sync.reconcile("sync", sync.reconcile()[1])
        self.assertEqual((data["removed"], data["unknown"]), (7, 1))
        self.assertIn(11, self.service.docs)

    def test_library_switch_same_index_is_refused(self):
        sync.reconcile("sync")
        self.sql("UPDATE library_id SET uuid='other'")
        with closing(sqlite3.connect(self.app)) as db, db:
            db.execute("UPDATE settings SET config_calibre_uuid='other'")
        sync.config.config_calibre_uuid = "other"
        self.service.writes.clear()
        with self.assertRaisesRegex(sync.MaintenanceError, "ownership"):
            sync.reconcile("sync")
        self.assertFalse(self.service.writes)

    def test_legacy_author_order_preserves_membership_and_duplicates(self):
        self.sql("INSERT INTO authors VALUES (2, 'another')")
        self.sql("INSERT INTO books_authors_link VALUES (1, 2)")
        self.service.exists = True
        self.service.docs = sync._catalog(self.app, self.path, "demo")[1]
        authors = self.service.docs[1]["authors"]
        authors.reverse()
        self.assertEqual(sync.reconcile()[0]["changed"], 0)
        authors.append("first")
        with self.assertRaisesRegex(sync.MaintenanceError, "ownership"):
            sync.reconcile()
        self.assertFalse(self.service.writes)

    def test_wait_and_timeout(self):
        self.service.status = "enqueued"

        def complete(_):
            self.service.status = "succeeded"

        with patch.object(sync.time, "sleep", side_effect=complete) as wait:
            sync.reconcile("sync")
            wait.assert_called_once()
        self.sql("UPDATE comments SET text='changed'")
        with patch.object(sync.time, "monotonic", side_effect=[0, 610]):
            with self.assertRaisesRegex(sync.MaintenanceError, "timeout"):
                sync.reconcile("sync")
        self.assertEqual(self.service.docs[1]["comments"], "sample")

    def test_service_error_when_configuring_new_index(self):
        self.service.on_write = lambda: setattr(self.service, "status", "canceled")
        with self.assertRaisesRegex(sync.MaintenanceError, "task"):
            sync.reconcile("sync")
        self.assertFalse(self.service.docs)
