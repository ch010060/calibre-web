"""Isolated file-backed SQLite pairs, a captured worker queue and a synthetic admin panel."""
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

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import admin, book_cleanup, database_maintenance as dbm
    from cps.tasks import maintenance as jobs

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


class DatabaseMaintenanceTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.app = self.root / "app.db"
        self.library = self.root / "library #1"
        self.library.mkdir()
        self.catalog = self.library / "metadata.db"
        self.args = self.app, self.library, "local-library"
        with closing(sqlite3.connect(str(self.catalog))) as c, c:
            c.executescript("""
                CREATE TABLE library_id(uuid TEXT);
                INSERT INTO library_id VALUES ('local-library');
                CREATE TABLE books(id INTEGER PRIMARY KEY);
                INSERT INTO books VALUES (1), (2);
            """)
        with closing(sqlite3.connect(str(self.app))) as c, c:
            c.execute("CREATE TABLE settings (config_calibre_dir TEXT, config_calibre_uuid TEXT)")
            c.execute("INSERT INTO settings VALUES (?, 'local-library')", (str(self.library),))
            for table in book_cleanup.BOOK_TABLES:
                c.execute("CREATE TABLE " + table + " (id INTEGER PRIMARY KEY, book_id INTEGER)")
            for table in book_cleanup.KOBO_CHILDREN:
                c.execute("CREATE TABLE " + table + " (kobo_reading_state_id INTEGER)")
            c.execute("INSERT INTO bookmark(book_id) VALUES (1),(3),(3)")
            c.execute("INSERT INTO kobo_reading_state VALUES (4,3)")
            c.execute("INSERT INTO kobo_statistics VALUES (4)")

    def enable_daily(self):
        with closing(sqlite3.connect(self.app)) as db, db:
            db.execute("ALTER TABLE settings ADD COLUMN schedule_auto_maintenance INTEGER DEFAULT 1")
            db.execute("CREATE TABLE thumbnail(id INTEGER PRIMARY KEY,entity_id,filename,type,uuid,resolution,"
                       "generated_at,expiration)")
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("INSERT INTO books VALUES (3)")

    def test_daily_backup_compares_actual_rows_including_wal(self):
        self.enable_daily()
        def daily():
            return dbm.maintain(*self.args, "daily")[0]

        first = daily()["backup"]
        with patch.object(dbm, "backup_pair", side_effect=AssertionError("duplicate backup")):
            self.assertNotIn("backup", daily())
        with closing(sqlite3.connect(self.app)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE bookmark SET book_id=2 WHERE id=1")
            db.commit()
            self.assertNotEqual(first, daily()["backup"])
            self.assertNotIn("backup", daily())
        with closing(sqlite3.connect(self.catalog)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO books VALUES (5)")
            db.commit()
            self.assertIn("backup", daily())
            self.assertNotIn("backup", daily())
        self.assertIn("backup", dbm.maintain(*self.args, "backup")[0])

    def test_daily_backup_guards_and_recovery(self):
        self.enable_daily()
        result, _ = dbm.maintain(*self.args, "daily")
        saved = self.root / ".calibre-web-backups" / result["backup"]
        (saved / "metadata.db").rename(saved / "missing")
        self.assertIn("backup", dbm.maintain(*self.args, "daily")[0])
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("DELETE FROM books WHERE id=3")
        with patch.object(dbm, "backup_pair", side_effect=OSError("full")), self.assertRaises(OSError):
            dbm.maintain(*self.args, "daily")
        self.assertEqual(dbm.maintain(*self.args, "scan")[0]["rows"], 4)
        result, _ = dbm.maintain(*self.args, "daily")
        self.assertEqual(result["rows"], 4)
        with closing(sqlite3.connect(self.root / ".calibre-web-backups" / result["backup"] / "app.db")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM bookmark").fetchone()[0], 3)
        self.assertEqual(dbm.maintain(*self.args, "scan")[0]["rows"], 0)
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("DELETE FROM books")
        with self.assertRaisesRegex(dbm.MaintenanceError, "empty"):
            dbm.maintain(*self.args, "daily")

    def test_daily_worker_reconciles_only_verified_data(self):
        from cps import schedule, meili_sync
        if __package__:
            from .test_meili_sync import Service
        else:
            from test_meili_sync import Service
        self.enable_daily()
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("ALTER TABLE books ADD COLUMN title DEFAULT 'sample'")
            db.execute("ALTER TABLE books ADD COLUMN path DEFAULT 'sample'")
            db.execute("ALTER TABLE books ADD COLUMN has_cover INTEGER DEFAULT 0")
            db.execute("ALTER TABLE books ADD COLUMN uuid TEXT")
            db.execute("UPDATE books SET uuid='test-' || id")
            db.execute("CREATE TABLE data(book, format, name, uncompressed_size)")
            db.execute("CREATE TABLE custom_columns(id, label, datatype)")
            db.execute("CREATE TABLE comments(book, text)")
            db.execute("CREATE TABLE languages(id INTEGER PRIMARY KEY, lang_code)")
            db.execute("CREATE TABLE books_languages_link(book, lang_code)")
            for table, field in (("authors", "author"), ("tags", "tag"), ("publishers", "publisher"),
                                 ("series", "series")):
                db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, name)")
                db.execute(f"CREATE TABLE books_{table}_link(book, {field})")
        cache = self.root / "cache"
        def page(book):
            dest = cache / "content_thumbs/books/000" / str(book) / "v2s_p000001_w160.webp"
            dest.parent.mkdir(parents=True)
            dest.write_bytes(b"sample")
            return dest
        live, old, unknown = page(1), page(3), page(99)
        service = Service()
        conf = SimpleNamespace(config_use_google_drive=False, schedule_auto_maintenance=True,
                               config_calibre_dir=str(self.library), config_calibre_uuid=self.args[2],
                               config_meilisearch_enabled=True, schedule_meilisearch_sync=True,
                               config_meilisearch_host=service.host, config_meilisearch_index="books",
                               config_meilisearch_api_key=None, schedule_generate_book_covers=False,
                               schedule_generate_series_covers=False, config_content_thumbs_enabled=False)
        for obj, key, value in ((schedule, "config", conf), (meili_sync, "config", conf),
                                (meili_sync.ub, "app_DB_path", str(self.app)), (schedule.constants, "CACHE_DIR", str(cache)),
                                (meili_sync.meili, "is_enabled", lambda: True), (meili_sync.meili, "requests", service)):
            ctx = patch.object(obj, key, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        tasks = schedule.get_scheduled_tasks(False)
        self.assertEqual(len(tasks), 1)
        factory = tasks[0][0]
        def run():
            job = factory()
            job.start(None)
            return job.error
        self.assertIsNone(run())
        self.assertEqual(set(service.docs), {1, 2, 3})
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("DELETE FROM books WHERE id=3")
        with patch.object(dbm, "backup_pair", side_effect=OSError("full")):
            self.assertTrue(run())
        self.assertTrue(old.exists())
        self.assertIn(3, service.docs)
        with patch.object(service, "request", side_effect=ConnectionError("offline")):
            self.assertTrue(run())
        self.assertFalse(old.exists())
        self.assertIn(3, service.docs)
        self.assertIsNone(run())
        self.assertTrue(live.exists() and unknown.exists())
        self.assertFalse(old.exists())
        self.assertEqual(set(service.docs), {1, 2})
        self.assertEqual(dbm.maintain(*self.args, "scan")[0]["rows"], 0)
        conf.schedule_auto_maintenance = False
        self.assertTrue(run())
        self.assertIsInstance(schedule.get_scheduled_tasks(False)[0][0](), jobs.TaskDatabaseMaintenance)

    def test_backup(self):
        with closing(sqlite3.connect(str(self.app))) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO bookmark(book_id) VALUES (2)")
            db.commit()
            result, _ = dbm.maintain(*self.args, "backup")
            folder = self.root / ".calibre-web-backups" / result["backup"]
            for path, table, count in ((self.app, "bookmark", 4), (self.catalog, "books", 2)):
                copy = folder / path.name
                self.assertTrue(copy.is_file())
                with closing(sqlite3.connect(str(copy))) as backup, closing(sqlite3.connect(":memory:")) as restore:
                    backup.backup(restore)
                    self.assertEqual(restore.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                    self.assertEqual(restore.execute("SELECT COUNT(*) FROM " + table).fetchone(), (count,))

    def test_catalog_wal(self):
        with closing(sqlite3.connect(str(self.catalog))) as catalog:
            catalog.execute("PRAGMA journal_mode=WAL")
            catalog.execute("INSERT INTO books VALUES (4)")
            catalog.commit()
            report, approval = dbm.maintain(*self.args, "scan")
            self.assertEqual(report["books"], 3)
            result, _ = dbm.maintain(*self.args, "cleanup", approval)
            self.assertEqual(result["rows"], 4)
            self.assertEqual(catalog.execute("SELECT COUNT(*) FROM books").fetchone(), (3,))

    def test_cleanup(self):
        original = self.app.read_bytes()
        catalog = self.catalog.read_bytes()
        result, approval = dbm.maintain(*self.args, "scan")
        self.assertEqual((result["books"], result["missing"], result["rows"]), (2, 1, 4))
        self.assertEqual(original, self.app.read_bytes())
        result, _ = dbm.maintain(*self.args, "cleanup", approval)
        backup = self.root / ".calibre-web-backups" / result["backup"] / "app.db"
        with closing(sqlite3.connect(str(backup))) as saved, closing(sqlite3.connect(str(self.app))) as live:
            self.assertEqual(saved.execute("SELECT COUNT(*) FROM bookmark").fetchone(), (3,))
            self.assertEqual(live.execute("SELECT book_id FROM bookmark").fetchall(), [(1,)])
        self.assertEqual(catalog, self.catalog.read_bytes())
        self.assertEqual(dbm.maintain(*self.args, "scan")[0]["missing"], 0)
        with self.assertRaises(dbm.MaintenanceError):
            dbm.maintain(*self.args, "cleanup", approval)

    def test_guards(self):
        initial = self.app.read_bytes()
        _, approval = dbm.maintain(*self.args, "scan")
        with self.assertRaisesRegex(dbm.MaintenanceError, "library"):
            dbm.maintain(self.app, self.library, "other", "cleanup", approval)
        with self.assertRaises(OSError):
            dbm.maintain(self.app, self.root / "offline", self.args[2], "cleanup", approval)
        with patch.object(dbm, "backup_pair", side_effect=OSError("storage full")), self.assertRaises(OSError):
            dbm.maintain(*self.args, "cleanup", approval)
        with closing(sqlite3.connect(str(self.catalog))) as catalog, catalog:
            catalog.execute("INSERT INTO books VALUES (3)")
        with self.assertRaisesRegex(dbm.MaintenanceError, "changed"):
            dbm.maintain(*self.args, "cleanup", approval)
        with closing(sqlite3.connect(str(self.catalog))) as catalog, catalog:
            catalog.execute("DELETE FROM books")
        with self.assertRaisesRegex(dbm.MaintenanceError, "empty"):
            dbm.maintain(*self.args, "cleanup", approval)
        self.assertEqual(initial, self.app.read_bytes())

    def test_rollback(self):
        _, approval = dbm.maintain(*self.args, "scan")
        with closing(sqlite3.connect(str(self.app))) as db, db:
            db.execute("CREATE TRIGGER fail BEFORE DELETE ON bookmark BEGIN SELECT RAISE(ABORT,'abort'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            dbm.maintain(*self.args, "cleanup", approval)
        self.assertEqual(dbm.maintain(*self.args, "scan")[0]["rows"], 4)

    def test_tasks(self):
        server = Flask(__name__)
        server.secret_key = "test"
        server.testing = True
        login = LoginManager(server)
        server.add_url_rule("/maintenance", "admin.database_maintenance",
                            admin.database_maintenance, methods=["GET", "POST"])

        @login.request_loader
        def user(req):
            uid = int(req.headers.get("Account", 1))
            return SimpleNamespace(id=uid, name=str(uid), is_authenticated=True, role_admin=lambda: uid != 3)

        queued = []
        client = server.test_client()
        conf = SimpleNamespace(config_calibre_dir=self.library, config_calibre_uuid=self.args[2],
                               config_use_google_drive=False)
        with patch.object(jobs.ub, "app_DB_path", self.app), patch.multiple(
                jobs, config=conf, _approval=None, _last=None, _scan=None, _running=None), patch.object(
                jobs.WorkerThread, "add", side_effect=lambda name, job: queued.append(job)):
            self.assertEqual(client.get("/maintenance", headers={"Account": "3"}).status_code, 403)
            self.assertEqual(client.post("/maintenance", json={"action": "scan"}, headers={"Account": "3"}).status_code, 403)
            self.assertEqual(client.post("/maintenance", json={"action": "cleanup"}).status_code, 409)
            jobs.TaskDatabaseMaintenance().run(None)
            self.assertNotIn("token", client.get("/maintenance").json)
            self.assertEqual(client.post("/maintenance", json={"action": "scan"}).status_code, 202)
            self.assertEqual(client.post("/maintenance", json={"action": "backup"}).status_code, 409)
            queued.pop().run(None)
            state = client.get("/maintenance").json
            self.assertEqual(state["scan"]["rows"], 4)
            self.assertNotIn("token", client.get("/maintenance", headers={"Account": "2"}).json)
            payload = dict(action="cleanup", token=state["token"], confirm=True)
            self.assertEqual(client.post("/maintenance", json=payload, headers={"Account": "2"}).status_code, 409)
            with patch.dict(jobs._approval, {"until": 0}):
                self.assertEqual(client.post("/maintenance", json=payload).status_code, 409)
            self.assertEqual(client.post("/maintenance", json=dict(payload, confirm=False)).status_code, 409)
            self.assertEqual(client.post("/maintenance", json=payload).status_code, 202)
            queued.pop().run(None)
            self.assertEqual(client.get("/maintenance").json["backups"], 1)
            self.assertEqual(client.post("/maintenance", json=payload).status_code, 409)
            self.assertEqual(dbm.maintain(*self.args, "scan")[0]["rows"], 0)


@skipUnless(sync_playwright, "Browser probes need Playwright")
class MaintenanceUITest(TestCase):
    def test_browser(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.globals.update(_=str, csrf_token=lambda: "csrf", url_for=lambda endpoint: "/maintenance")
        panel = env.get_template("database_maintenance.html").render(g={"user": {"locale": "zh_Hant_TW"}})
        html = ('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/css/libs/bootstrap.min.css">'
                '<link rel="stylesheet" href="/static/css/database-maintenance.css">'
                '<div class="container-fluid">' + panel + '</div>'
                '<script src="/static/js/database-maintenance.js"></script>')
        actions = []

        def handle(route):
            if route.request.url != SITE + "/maintenance":
                return serve_library(route, html)
            if route.request.method == "POST":
                self.assertEqual(route.request.headers["x-csrftoken"], "csrf")
                actions.append(route.request.post_data_json)
            result = {"action": "scan", "books": 4000, "missing": 3, "counts": {"bookmark": 4}, "rows": 4,
                      "time": "2026-01-01T12:00:00Z"}
            return route.fulfill(json=dict(scan=result, token="synthetic", expires=600, last=result))

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            for width in (1440, 820, 390):
                page = browser.new_page(viewport={"width": width, "height": 1024}, has_touch=width < 900)
                page.set_default_timeout(4000)
                page.route("**/*", handle)
                page.goto(SITE)
                page.locator("[data-job=scan]").click()
                page.locator("[data-review]").click()
                self.assertIn("失聯", page.locator("[data-impact]").inner_text())
                page.locator("[data-cancel]").click()
                self.assertEqual(actions[-1], {"action": "scan"})
                page.locator("[data-review]").click()
                page.locator("dialog [type=submit]").click()
                self.assertTrue(page.locator("dialog").is_visible())
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                page.locator("dialog input").check()
                with page.expect_response(SITE + "/maintenance"):
                    page.locator("dialog [type=submit]").click()
                self.assertEqual(actions[-1], dict(action="cleanup", token="synthetic", confirm=True))
                page.close()
            browser.close()
