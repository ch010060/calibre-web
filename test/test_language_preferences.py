"""Per-account language switches against isolated metadata and profile UI."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from flask import Flask
from flask_login import LoginManager
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from cps import constants, language_preferences as prefs, ub

if __package__:
    from .test_profile_avatar_ui import SITE, profile_html, serve_library, sync_playwright
else:
    from test_profile_avatar_ui import SITE, profile_html, serve_library, sync_playwright


class LanguagePreferencesTest(unittest.TestCase):
    path = "/ajax/language-badges"

    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        ub.Base.metadata.create_all(engine)
        accounts = sessionmaker(bind=engine, expire_on_commit=False)()
        self.addCleanup(accounts.close)
        for uid in (1, 2, 3):
            accounts.add(ub.User(id=uid, name=str(uid), email=f"{uid}@example.invalid",
                                 role=constants.ROLE_ANONYMOUS if uid == 3 else 0))
        accounts.add(ub.ArchivedBook(user_id=1, book_id=7, is_archived=True))
        accounts.commit()
        self.user = accounts.query(ub.User).filter_by(id=1).one()
        catalog = create_engine("sqlite://")
        self.addCleanup(catalog.dispose)
        with catalog.begin() as conn:
            conn.execute(text("CREATE TABLE books(id INTEGER PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE languages(id INTEGER PRIMARY KEY, lang_code TEXT)"))
            conn.execute(text("CREATE TABLE books_languages_link(book INTEGER, lang_code INTEGER)"))
            conn.execute(text("INSERT INTO books VALUES (1),(2),(3),(4),(5),(6),(7)"))
            conn.execute(text("INSERT INTO languages VALUES (1,'zho'),(2,'chi'),(3,'JPN'),(4,'eng'),(5,'')"))
            conn.execute(text("INSERT INTO books_languages_link VALUES (1,1),(1,2),(2,2),(2,3),(3,4),(5,5),(7,3)"))
        library = sessionmaker(bind=catalog)()
        self.addCleanup(library.close)
        visible = prefs.db.CalibreDB()
        visible.session = library
        visible.config = SimpleNamespace(config_restricted_column=None)
        for target, key, value in [(ub, "session", accounts), (prefs, "calibre_db", visible)]:
            mocked = patch.object(target, key, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        app = Flask(__name__)
        app.testing = True
        login = LoginManager(app)
        login.request_loader(lambda req: accounts.query(ub.User).filter_by(id=int(req.headers.get("Account", "1"))).first())
        app.register_blueprint(prefs.language_preferences)
        self.client = app.test_client()

    def test_counts_visible_distinct_in_each_language_and_preserves_other_settings(self):
        snapshot = self.client.get(self.path)
        self.assertTrue(snapshot.cache_control.no_store)
        self.assertEqual(snapshot.json["counts"], {"zh": 2, "ja": 1, "unset": 3})
        self.assertEqual(snapshot.json["enabled"], ["zh"])
        table = ub.User.__table__
        ub.session.execute(table.update().where(table.c.id == 1).values(view_settings={"other": {"test": 1}}))
        for enabled in (["zh", "ja"], ["ja"], []):
            response = self.client.post(self.path, json=dict(account=1, enabled=enabled))
            self.assertEqual(response.json["enabled"], enabled)
            self.assertEqual(self.client.get(self.path).json["enabled"], enabled)
            self.assertEqual(self.user.view_settings["other"], {"test": 1})
            self.assertEqual(self.client.get(self.path, headers={"Account": "2"}).json["enabled"], ["zh"])

    def test_account_filters_limit_counts(self):
        self.assertEqual(self.client.get(self.path, headers={"Account": "2"}).json["counts"]["ja"], 2)
        self.user.default_language = "zho"
        self.assertEqual(self.client.get(self.path).json["counts"], {"zh": 1, "ja": 0, "unset": 0})
        self.user.default_language = "fra"
        self.assertEqual(self.client.get(self.path).json["counts"], {"zh": 0, "ja": 0, "unset": 0})

    def test_rejects_invalid_or_stale_data(self):
        for enabled in ([""], ["zh", "zh"], [True], [["zh"]], "zh", {}, None):
            self.assertEqual(self.client.post(self.path, json=dict(account=1, enabled=enabled)).status_code, 400)
        for account, status in [(2, 409), (True, 400)]:
            self.assertEqual(self.client.post(self.path, json=dict(account=account, enabled=[])).status_code, status)
        for uid in (3, 4):
            self.assertIn(self.client.get(self.path, headers={"Account": str(uid)}).status_code, (401, 403))
        self.assertEqual(self.user.view_settings, {})

    def test_only_edit_own_profile(self):
        self.assertIn('id="language-badges-open"', profile_html())
        self.assertNotIn('id="language-badges-open"', profile_html(profile=False))


@unittest.skipUnless(sync_playwright, "Requires Playwright")
class LanguagePreferencesUI(unittest.TestCase):
    def test_continuous_books_account_setting(self):
        self.assertNotIn('id="library-continuous"', profile_html(profile=False))
        html = profile_html()
        posts = []
        reads = []

        def route(handler):
            req = handler.request
            if urlsplit(req.url).path != "/web.library_continuous":
                return serve_library(handler, html)
            if req.method == "POST":
                posts.append((req.headers.get("x-csrftoken"), req.post_data_json))
                if req.post_data_json["enabled"]:
                    return handler.fulfill(status=503)
                return handler.fulfill(json={"enabled": False})
            reads.append(req.method)
            return handler.fulfill(json={"enabled": True})

        with sync_playwright() as p:
            for engine, kwargs in ((p.chromium, {"channel": "chrome"}), (p.webkit, {})):
                browser = engine.launch(**kwargs)
                page = browser.new_page(viewport=dict(width=393, height=852), has_touch=True)
                page.set_default_timeout(3500)
                page.route("**/*", route)
                page.goto(SITE)
                toggle = page.locator("#library-continuous")
                self.assertEqual(reads, [])
                self.assertTrue(toggle.is_checked())
                page.evaluate("""() => window.addEventListener('library-continuous', e => window.enabled = e.detail)""")
                page.tap("label[for=library-continuous]")
                page.wait_for_function("window.enabled === false && document.documentElement.dataset.continuous === '0'")
                self.assertEqual(posts.pop(), ("csrf", {"enabled": False}))
                toggle.press("Space")
                page.wait_for_function("document.getElementById('library-continuous-status').textContent.includes('無法')")
                self.assertFalse(toggle.is_checked())
                self.assertEqual(posts.pop(), ("csrf", {"enabled": True}))
                page.evaluate("""() => {
                    document.dispatchEvent(new Event('visibilitychange'));
                    window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
                }""")
                page.wait_for_function("window.enabled === true && document.documentElement.dataset.continuous === '1'")
                self.assertTrue(toggle.is_checked())
                self.assertEqual(reads, ["GET"])
                reads.clear()
                browser.close()

    def test_switches_preview_and_save(self):
        html = profile_html()
        posts = []

        def route(handler):
            req = handler.request
            if urlsplit(req.url).path == "/language_preferences.preferences":
                if req.method == "POST":
                    posts.append((req.headers.get("x-csrftoken"), req.post_data_json))
                return handler.fulfill(json=dict(account=1, enabled=["zh"], counts=dict(zh=2056, ja=940, unset=393)))
            return serve_library(handler, html)

        with sync_playwright() as p:
            for engine, kwargs in ((p.chromium, {"channel": "chrome"}), (p.webkit, {})):
                browser = engine.launch(**kwargs)
                for width in (1440, 834, 393):
                    page = browser.new_page(viewport=dict(width=width, height=852), has_touch=width < 900)
                    page.set_default_timeout(3500)
                    page.route("**/*", route)
                    page.goto(SITE)
                    page.click("#language-badges-open")
                    page.wait_for_selector(".lg-note:visible")
                    self.assertEqual(page.locator(".lg-sample .book-language-flag:visible").count(), 1)
                    page.click("#language-badges [role=switch][data-language=ja]")
                    self.assertEqual(page.locator(".lg-sample .book-language-flag:visible").count(), 2)
                    self.assertTrue(page.locator("#language-badges-dialog").evaluate("el => el.scrollWidth <= el.clientWidth"))
                    for key, tone in (("zh", "rgb(255, 219, 71)"), ("ja", "rgb(178, 230, 255)")):
                        row = page.locator("#language-badges [role=switch][data-language=" + key + "]")
                        for selector in (".lg-swatch", ".lg-toggle"):
                            self.assertEqual(row.locator(selector).evaluate("el => getComputedStyle(el).backgroundColor"), tone)
                        flag = page.locator(".lg-sample .book-language-flag[data-language=" + key + "]")
                        self.assertEqual(flag.evaluate("el => getComputedStyle(el, '::before').backgroundColor"), tone)
                    page.click(".lg-default")
                    page.click("#language-badges [role=switch][data-language=zh]")
                    self.assertEqual(page.locator(".lg-sample .book-language-flag:visible").count(), 0)
                    page.click(".lg-save")
                    page.wait_for_selector("#language-badges-dialog", state="hidden")
                    self.assertEqual(posts.pop(), ("csrf", {"account": 1, "enabled": []}))
                    page.close()
                browser.close()
