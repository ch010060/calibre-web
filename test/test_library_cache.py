"""All destructive cases run on synthetic files inside a private temporary directory."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from jinja2 import Environment, FileSystemLoader

import cps

with NamedTemporaryFile() as gd, patch.object(cps.cli_param, "gd_path", gd.name, create=True):
    from cps import admin, cache_maintenance as cache, library_history, schedule
    from cps.tasks import library_maintenance as jobs

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


class CacheTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.app, self.library, self.cache = root / "app.db", root / "library", root / "cache"
        self.library.mkdir()
        self.args = self.app, self.library, "test", self.cache
        self.catalog = self.library / "metadata.db"
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.executescript("""
                CREATE TABLE library_id(uuid);
                INSERT INTO library_id VALUES ('test');
                CREATE TABLE books(id INTEGER PRIMARY KEY, path, has_cover);
                INSERT INTO books VALUES (1, 'sample', 0);
                CREATE TABLE data(book, format, name);
            """)
        with closing(sqlite3.connect(self.app)) as db, db:
            db.execute("CREATE TABLE settings(config_calibre_dir,config_calibre_uuid)")
            db.execute("INSERT INTO settings VALUES (?, 'test')", (str(self.library),))
            db.execute("CREATE TABLE thumbnail(id INTEGER PRIMARY KEY,entity_id,filename,type,uuid,resolution)")
            for i, kind in ((1, 1), (2, 1), (3, 2)):
                uid = "00000000-0000-4000-8000-%012d" % i
                db.execute("INSERT INTO thumbnail VALUES (?,?,?,?,?,1)", (i, i, uid+".jpg", kind, uid))
                self.write("thumbnails/00/" + uid + ".jpg")
        library_history.remember_ids(self.app, "test", [1, 2, 3])
        self.live = self.write("content_thumbs/books/000/1/p000001_w160.jpg")
        self.stale = self.write("content_thumbs/books/000/2/v2s_p000001_w160.webp")
        self.write("content_thumbs/books/000/2/_page_count.txt")
        self.unknown = self.write("content_thumbs/books/000/4/p000001_w160.jpg")
        self.keep = self.write("content_thumbs/books/000/2/other.jpg")

    def write(self, name):
        path = self.cache / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"sample")
        return path

    def test_preview_apply_and_rescan(self):
        link = self.stale.with_name("p000002_w160.jpg")
        link.symlink_to(self.live)
        result, plan = cache.maintain_cache(*self.args)
        self.assertEqual((result["cover_rows"], result["content_files"], result["unknown"]), (1, 2, 1))
        self.assertTrue(self.stale.exists())
        result, _ = cache.maintain_cache(*self.args, approved=plan)
        self.assertEqual(result["removed"], 3)
        for path in (self.live, self.unknown, self.keep, link):
            self.assertTrue(path.exists())
        self.assertFalse(self.stale.exists())
        with closing(sqlite3.connect(self.app)) as db:
            self.assertEqual(db.execute("SELECT id FROM thumbnail ORDER BY id").fetchall(), [(1,), (3,)])
        self.assertIsNone(cache.maintain_cache(*self.args)[1])

    def test_approval_invalid_after_change(self):
        _, plan = cache.maintain_cache(*self.args)
        self.stale.write_bytes(b"changed")
        with self.assertRaisesRegex(cache.MaintenanceError, "changed"):
            cache.maintain_cache(*self.args, approved=plan)
        _, plan = cache.maintain_cache(*self.args)
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("INSERT INTO books VALUES (2,'restored',0)")
        with self.assertRaisesRegex(cache.MaintenanceError, "changed"):
            cache.maintain_cache(*self.args, approved=plan)
        self.assertTrue(self.stale.exists())

    def test_wrong_library_empty_library_and_symlink(self):
        with self.assertRaisesRegex(cache.MaintenanceError, "library"):
            cache.maintain_cache(self.app, self.library, "different", self.cache)
        alias = self.cache.parent / "alias"
        alias.symlink_to(self.cache, target_is_directory=True)
        with self.assertRaisesRegex(cache.MaintenanceError, "library"):
            cache.maintain_cache(self.app, self.library, "test", alias)
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("DELETE FROM books")
        with self.assertRaisesRegex(cache.MaintenanceError, "empty"):
            cache.maintain_cache(*self.args)
        self.assertTrue(self.stale.exists())

    def test_daily_inventory_and_user_bound_approval(self):
        server = Flask(__name__)
        server.secret_key = "test"
        login = LoginManager(server)
        server.add_url_rule("/cache", "admin.thumbnail_maintenance", admin.thumbnail_maintenance, methods=["GET","POST"])

        @login.request_loader
        def account(req):
            uid = int(req.headers.get("Account", 1))
            return SimpleNamespace(id=uid, name=str(uid), is_authenticated=True, role_admin=lambda: uid != 3)

        client = server.test_client()
        conf = SimpleNamespace(config_calibre_dir=self.library, config_calibre_uuid="test", config_use_google_drive=False,
                               schedule_generate_book_covers=True, config_content_thumbs_enabled=True,
                               schedule_generate_series_covers=False, config_meilisearch_enabled=False)
        queued = []
        with patch.object(jobs.ub, "app_DB_path", self.app), patch.object(jobs.constants, "CACHE_DIR", self.cache), \
                patch.object(jobs, "config", conf), patch.object(schedule, "config", conf), \
                patch.object(jobs.WorkerThread, "add", side_effect=lambda name, task: queued.append(task)):
            task = next(factory() for factory, name, _ in schedule.get_scheduled_tasks() if name == "scan thumbnail cache")
            task.start(None)
            self.assertNotIn("token", client.get("/cache").json)
            self.assertTrue(self.stale.exists())
            self.assertEqual(client.post("/cache", json=dict(action="scan"), headers={"Account": "3"}).status_code, 403)
            self.assertEqual(client.post("/cache", json=dict(action="scan")).status_code, 202)
            self.assertEqual(client.post("/cache", json=dict(action="scan")).status_code, 409)
            queued.pop().start(None)
            request = dict(action="cleanup", confirm=True, token=client.get("/cache").json["token"])
            self.assertEqual(client.post("/cache", json=request, headers={"Account": "2"}).status_code, 409)
            self.assertEqual(client.post("/cache", json=request).status_code, 202)
            queued.pop().start(None)
            self.assertEqual(client.post("/cache", json=request).status_code, 409)
            self.assertEqual(client.get("/cache").json["last"]["removed"], 3)


@skipUnless(sync_playwright, "Browser tests require Playwright")
class PanelUI(TestCase):
    def test_review(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.globals.update(_=str, csrf_token=lambda: "csrf", url_for=lambda endpoint: "/" + endpoint)
        panel = env.get_template("library_maintenance.html").render(g=dict(user=dict(locale="zh_Hant_TW")),
            config=dict(schedule_generate_book_covers=True, config_content_thumbs_enabled=True,
                        config_meilisearch_enabled=True))
        html = ('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/css/libs/bootstrap.min.css">'
                '<link rel="stylesheet" href="/static/css/library-maintenance.css"><div class="container-fluid">' +
                panel + '</div><script src="/static/js/library-maintenance.js"></script>')
        actions = []

        def handle(route):
            if not route.request.url.startswith(SITE + "/admin."):
                return serve_library(route, html)
            if route.request.method == "POST":
                self.assertEqual(route.request.headers["x-csrftoken"], "csrf")
                actions.append(route.request.post_data_json)
            result = dict(action="scan", books=32, cover_files=2, content_files=9, cover_rows=2, bytes=2200,
                          time="2026-01-01T12:00:00Z")
            if route.request.url.endswith("search_maintenance"):
                result = dict(action="scan", library=30, indexed=32, missing=2, changed=1, stale=3,
                              unknown=1, needs_confirmation=True, time="2026-01-01T12:00:00Z",
                              vector_status="missing", vector_missing=5, vector_repairable=4, embedded=23)
            route.fulfill(json=dict(token="synthetic", expires=600, last=result))

        with sync_playwright() as browser_api:
            browser = browser_api.chromium.launch(channel="chrome", headless=True)
            for width in (1440, 820, 390):
                page = browser.new_page(viewport=dict(width=width, height=1024), has_touch=width < 900)
                page.set_default_timeout(3500)
                page.route("**/*", handle)
                page.goto(SITE)
                page.locator('[data-kind="cache"] [data-job="scan"]').click()
                page.locator('[data-job="cleanup"]').click()
                self.assertIn("11", page.locator("[data-impact]").inner_text())
                page.locator("[data-cancel]").click()
                self.assertEqual(actions[-1], {"action":"scan"})
                page.locator('[data-job="cleanup"]').click()
                page.locator("dialog input").check()
                with page.expect_response(SITE + "/admin.thumbnail_maintenance"):
                    page.locator("dialog [type=submit]").click()
                self.assertEqual(actions[-1], dict(action="cleanup", confirm=True, token="synthetic"))
                page.locator('[data-kind="cache"] summary').click()
                page.locator('[data-kind="search"] [data-job="scan"]').click()
                page.locator('[data-job="sync"]').click()
                self.assertIn("移除 3", page.locator("[data-impact]").inner_text())
                self.assertIn("補齊 AI 向量 5", page.locator("[data-impact]").inner_text())
                page.keyboard.press("Escape")
                page.locator('[data-job="repair"]').click()
                self.assertIn("補齊 4 筆", page.locator("[data-impact]").inner_text())
                self.assertNotIn("移除", page.locator("[data-impact]").inner_text())
                page.keyboard.press("Escape")
                self.assertEqual(actions[-1], {"action": "scan"})
                page.locator('[data-job="repair"]').click()
                page.locator("dialog input").check()
                with page.expect_response(SITE + "/admin.search_maintenance"):
                    page.locator("dialog [type=submit]").click()
                self.assertEqual(actions[-1], dict(action="repair", confirm=True, token="synthetic"))
                page.locator('[data-kind="search"] summary').click()
                page.locator('[data-job="rebuild"]').click()
                self.assertIn("全部書籍 30", page.locator("[data-impact]").inner_text())
                page.locator("dialog input").check()
                with page.expect_response(SITE + "/admin.search_maintenance"):
                    page.locator("dialog [type=submit]").click()
                self.assertEqual(actions[-1], dict(action="rebuild", confirm=True, token="synthetic"))
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                page.close()
            browser.close()
