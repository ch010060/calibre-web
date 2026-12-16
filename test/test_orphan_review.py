"""Synthetic catalogs, thumbnails and search documents only."""
from contextlib import closing
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager

if __package__:
    from . import test_meili_sync as fixtures
    from .test_library_cache import admin
    from .test_admin_dashboard import dashboard_page, serve_dashboard, SITE, sync_playwright
else:
    import test_meili_sync as fixtures
    from test_library_cache import admin
    from test_admin_dashboard import dashboard_page, serve_dashboard, SITE, sync_playwright

from cps.tasks import orphan_review as review


class OrphanReviewTest(TestCase):
    def setUp(self):
        case = fixtures.MeiliSyncTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.catalog = case
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / "content_thumbs/books/000/77"
        self.folder.mkdir(parents=True)
        self.page = self.folder / "p000001.avif"
        self.page.write_bytes(b"synthetic page")
        with closing(sqlite3.connect(case.app)) as db, db:
            db.execute("CREATE TABLE thumbnail(id INTEGER PRIMARY KEY,entity_id,filename,type,uuid,resolution)")
        self.service = case.service
        self.service.exists = True
        self.service.docs = review.search._catalog(case.app, case.path, "demo")[1]
        self.service.docs[77] = dict(id=77, title="Synthetic title")
        self.vectors = {"test": {"embeddings": [[0.5]], "regenerate": False}}
        real = self.service.request

        def remote(method, url, **kwargs):
            if method == "GET" and url.endswith("/documents/77"):
                self.assertEqual(kwargs["params"], {"retrieveVectors": "true"})
                return SimpleNamespace(status_code=200, json=lambda: dict(self.service.docs[77], _vectors=self.vectors))
            return real(method, url, **kwargs)

        for obj, name, value in ((review.constants, "CACHE_DIR", self.root), (review, "config", review.search.config),
                                 (self.service, "request", remote),
                                 (review, "review_panel", review.Panel(review.ReviewTask, ("quarantine",)))):
            context = patch.object(obj, name, value)
            context.start()
            self.addCleanup(context.stop)

    def test_combined_archive_preserves_history_and_live_records(self):
        target = self.root / "recovered-legacy/77"
        target.mkdir(parents=True)
        (target / "document.json").write_bytes(b"earlier archive")
        result, _ = review._review()
        self.assertEqual(result["items"], [dict(book=77, index=True, cache=True, cover=False)])
        detail, plan = review._review(77)
        self.assertEqual(detail["pages"], 1)
        self.assertFalse(self.service.writes)
        result, _ = review._review(77, plan)
        archive = self.root / result["location"]
        self.assertEqual((archive / "pages/p000001.avif").read_bytes(), b"synthetic page")
        self.assertEqual(json.loads((archive / "document.json").read_bytes())["_vectors"], self.vectors)
        self.assertEqual((target / "document.json").read_bytes(), b"earlier archive")
        self.assertEqual(self.service.writes, [("/indexes/books/documents/delete-batch", [77])])
        self.assertEqual(set(self.service.docs), set(range(1, 12)))
        self.assertEqual(review._review()[0]["total"], 0)

    def test_changed_files_document_vectors_or_restored_book_refuse_commit(self):
        for change in (lambda: self.page.write_bytes(b"changed"),
                       lambda: self.vectors.update(test={"embeddings": [[1.0]]}),
                       lambda: self.service.docs[77].update(title="other"),
                       lambda: self.catalog.sql("INSERT INTO books VALUES(77,'restored')")):
            _, plan = review._review(77)
            change()
            with self.assertRaises(review.MaintenanceError):
                review._review(77, plan)
            self.assertTrue(self.page.is_file())
            self.assertFalse(self.service.writes)

    def test_unverified_cover_is_review_only(self):
        with closing(sqlite3.connect(self.catalog.app)) as db, db:
            db.execute("INSERT INTO thumbnail VALUES (1,77,'other',1,'other',1)")
        self.assertTrue(review._review()[0]["items"][0]["cover"])
        with self.assertRaisesRegex(review.MaintenanceError, "unsupported"):
            review._review(77)
        self.assertFalse(self.service.writes)

    def test_reappearance_after_archiving_aborts_before_relocation(self):
        _, plan = review._review(77)
        original = review._store

        def restore(path, data):
            original(path, data)
            if path.name == "document.json":
                self.catalog.sql("INSERT INTO books VALUES(77,'restored')")

        with patch.object(review, "_store", side_effect=restore):
            with self.assertRaisesRegex(review.MaintenanceError, "changed"):
                review._review(77, plan)
        self.assertTrue(self.page.is_file())
        self.assertFalse(self.service.writes)

    def test_failed_delete_keeps_archive_and_allows_index_only_retry(self):
        _, plan = review._review(77)
        self.service.status = "failed"
        with self.assertRaises(review.MaintenanceError):
            review._review(77, plan)
        target = self.root / "recovered-legacy/77"
        self.assertEqual(next(target.glob("*/pages/p000001.avif")).read_bytes(), b"synthetic page")
        self.assertEqual(json.loads(next(target.glob("*/document.json")).read_bytes())["_vectors"], self.vectors)
        self.assertIn(77, self.service.docs)
        self.service.status = "succeeded"
        result, new_plan = review._review(77)
        self.assertFalse(result["cache"])
        review._review(77, new_plan)
        self.assertNotIn(77, self.service.docs)
        self.assertEqual(len(list(target.glob("*/document.json"))), 2)

    def test_index_only_creates_missing_cache_root_only_on_confirmation(self):
        root = self.root / "fresh-cache"
        with patch.object(review.constants, "CACHE_DIR", root):
            self.assertEqual(review._review()[0]["items"], [dict(book=77, index=True, cache=False, cover=False)])
            _, plan = review._review(77)
            self.assertFalse(root.exists())
            result, _ = review._review(77, plan)
            archive = root / result["location"]
            self.assertEqual(json.loads((archive / "document.json").read_bytes())["_vectors"], self.vectors)
            self.assertNotIn(77, self.service.docs)

    def test_unverified_only_index_requires_individual_review(self):
        self.service.docs = {77: self.service.docs[77], 78: dict(id=78, title="Other")}
        with self.assertRaisesRegex(review.MaintenanceError, "ownership"):
            review.search.reconcile("sync")
        self.assertEqual(review._review()[0]["total"], 2)
        _, plan = review._review(77)
        self.assertFalse(self.service.writes)
        review._review(77, plan)
        self.assertEqual(set(self.service.docs), {78})
        self.assertEqual(review._review()[0]["total"], 1)

    def test_manual_review_blocks_active_id_collision_and_foreign_index_history(self):
        original = self.service.docs[1]
        self.service.docs[1] = dict(id=1, title="Unverified")
        with self.assertRaisesRegex(review.MaintenanceError, "ownership"):
            review._review(77)
        self.service.docs[1] = original
        identity = review.search._Index().identity()
        review.search._remember(self.catalog.app, "foreign", identity[0], {1: "foreign"}, [])
        with self.assertRaisesRegex(review.MaintenanceError, "ownership"):
            review._review(77)
        self.assertFalse(self.service.writes)

    def test_cache_only_and_index_only(self):
        doc = self.service.docs.pop(77)
        _, plan = review._review(77)
        review._review(77, plan)
        self.assertFalse(self.service.writes)
        self.service.docs[77] = doc
        _, plan = review._review(77)
        review._review(77, plan)
        self.assertNotIn(77, self.service.docs)

    def test_unsafe_files_archive_failure_or_missing_vectors_never_delete(self):
        _, plan = review._review(77)
        with patch.object(review, "_store", side_effect=OSError):
            with self.assertRaises(OSError):
                review._review(77, plan)
        with patch.object(review, "_document", return_value=self.service.docs[77]):
            with self.assertRaisesRegex(review.MaintenanceError, "unsupported"):
                review._review(77)
        (self.folder / "p000002.avif").symlink_to(self.page)
        with self.assertRaises(review.MaintenanceError):
            review._review(77)
        self.assertFalse(self.service.writes)
        self.assertTrue(self.page.exists())

    def test_admin_queue_and_single_use_user_bound_confirmation(self):
        server = Flask(__name__)
        server.secret_key = "test"
        login = LoginManager(server)
        server.add_url_rule("/review", "admin.orphan_review", admin.orphan_review, methods=["GET", "POST"])

        @login.request_loader
        def account(req):
            uid = int(req.headers.get("Account", 1))
            return SimpleNamespace(id=uid, name=str(uid), is_authenticated=True, role_admin=lambda: uid != 3)

        client = server.test_client()
        queued = []
        with patch("cps.tasks.library_maintenance.WorkerThread.add", side_effect=lambda name, task: queued.append(task)):
            scan = dict(action="scan", book=77)
            self.assertEqual(client.post("/review", json=scan, headers={"Account": "3"}).status_code, 403)
            self.assertEqual(client.post("/review", json=scan).status_code, 202)
            self.assertEqual(client.post("/review", json=scan).status_code, 409)
            queued.pop().start(None)
            token = client.get("/review").json["token"]
            payload = dict(action="quarantine", book=77, token=token, confirm=True)
            self.assertEqual(client.post("/review", json=payload, headers={"Account": "2"}).status_code, 409)
            self.assertEqual(client.post("/review", json=dict(payload, book=78)).status_code, 409)
            self.assertEqual(client.post("/review", json=payload).status_code, 202)
            queued.pop().start(None)
            self.assertEqual(client.post("/review", json=payload).status_code, 409)
            self.assertNotIn(77, self.service.docs)


@skipUnless(sync_playwright, "Browser tests require Playwright")
class OrphanReviewUi(TestCase):
    def test_review_confirm_and_rescan(self):
        html = dashboard_page()
        posts = []
        rescans = []

        def serve(route):
            req = route.request
            if req.url == SITE + "/admin.orphan_review":
                self.assertEqual(req.headers["x-csrftoken"], "csrf")
                posts.append(req.post_data_json)
                action = posts[-1]["action"]
                result = dict(action=action)
                if action == "list":
                    result.update(total=1, items=[dict(book=77, cache=True, index=True)])
                if action == "scan":
                    result.update(book=77, title="<em>Test</em>", cache=True, pages=2, size=100, index=True)
                if action == "quarantine":
                    result.update(book=77, location="recovered-legacy/77/sample")
                return route.fulfill(json=dict(running=None, last=result, token="test"))
            if req.method == "POST":
                rescans.append(req.url)
            return serve_dashboard(route, html)

        with sync_playwright() as browser_api:
            browser = browser_api.chromium.launch(channel="chrome")
            for width in (1440, 820, 390):
                page = browser.new_page(viewport={"width": width, "height": 1000}, has_touch=width < 1000)
                page.set_default_timeout(3500)
                page.route("**/*", serve)
                page.goto(SITE)
                page.locator(".ad-nav a[href='#maintenance']").click()
                panel = page.locator("#orphan-review")
                panel.locator("[data-list]").click()
                panel.locator("li button").click()
                panel.locator("dialog[open]").wait_for()
                self.assertIn("<em>Test</em>", panel.locator("dialog").inner_text())
                self.assertEqual(panel.locator("dialog em").count(), 0)
                self.assertTrue(panel.locator("[data-dismiss]").evaluate("b => b === document.activeElement"))
                page.keyboard.press("Escape")
                self.assertEqual(posts[-1]["action"], "scan")
                panel.locator("li button").click()
                panel.locator("dialog input").check()
                rescans.clear()
                panel.locator("[type=submit]").click()
                panel.get_by_text("recovered-legacy", exact=False).filter(has_text="sample").wait_for()
                page.wait_for_load_state("networkidle")
                self.assertEqual(posts[-1], dict(action="quarantine", token="test", confirm=True, book=77))
                self.assertEqual(set(rescans), {SITE + "/admin.thumbnail_maintenance", SITE + "/admin.search_maintenance"})
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                page.close()
            browser.close()
