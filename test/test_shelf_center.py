"""End-to-end shelf lifecycle with isolated accounts, temporary storage and invented metadata."""
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from . import test_smart_filters as fixture
    from .test_library_controls import ROOT, SITE, library_page, serve_library, sync_playwright
else:
    import test_smart_filters as fixture
    from test_library_controls import ROOT, SITE, library_page, serve_library, sync_playwright

from cps import db, shelf_center, smart_filters, ub


class ShelfCenterTest(unittest.TestCase):
    def setUp(self):
        base = fixture.SmartFiltersTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.sql = base.sql
        self.user = base.user
        self.user.show_detail_random = lambda: False
        library = smart_filters.calibre_db
        library.config.config_books_per_page = 2
        for model in (ub.SmartShelf, ub.ShelfPreference, ub.ShelfArchive):
            model.__table__.create(self.sql.connection(), checkfirst=True)
        p = patch.multiple(shelf_center, current_user=self.user, calibre_db=library, config=library.config)
        p.start()
        self.addCleanup(p.stop)
        app = base.app
        app.testing = True
        app.add_url_rule("/manage", "manage", shelf_center.action, methods=["POST"])
        app.add_url_rule("/preview", "preview", shelf_center.preview, methods=["POST"])
        app.add_url_rule("/book/<int:book_id>", "web.get_cover")
        app.add_url_rule("/manual/<int:shelf_id>", "shelf.show_shelf")
        app.add_url_rule("/smart/<int:book_id>/<sort_param>/<int:page>", "smart", shelf_center.render_smart)
        self.client = app.test_client()

    def test_dynamic(self):
        self.sql.query(ub.ReadBook).filter_by(user_id=7, book_id=2).update({"read_status": ub.ReadBook.STATUS_UNREAD})
        self.sql.commit()
        rules = dict(advanced=dict(include_tag=["1"], book_title="Book"), read_state="unread")
        data = dict(name="Test", action="save", rules=rules, sort="abc", home=True)
        response = self.client.post("/manage", json=data)
        self.assertEqual(response.status_code, 200)
        key = response.json["id"]
        target = dict(kind="smart", id=key)
        preview = lambda: self.client.post("/preview", json=target).json
        self.assertEqual(preview()["covers"], ["/book/2"])
        self.assertTrue(self.sql.query(ub.ShelfPreference).one().home)
        self.sql.execute(db.books_tags_link.insert(), dict(book=3, tag=1))
        self.sql.commit()
        self.assertEqual(preview()["count"], 2)
        with patch.object(shelf_center, "render_title_template", return_value="ok") as render:
            self.assertEqual(self.client.get("/smart/1/stored/1").status_code, 200)
            self.assertEqual(render.call_args.kwargs["pagination"].total_count, 2)
            self.assertEqual(render.call_args.kwargs["order"], "abc")
        self.sql.query(ub.ReadBook).filter_by(user_id=7, book_id=2).update({"read_status": ub.ReadBook.STATUS_FINISHED})
        self.sql.commit()
        self.assertEqual(preview()["covers"], ["/book/3"])
        self.assertEqual(self.client.post("/manage", json=data).status_code, 409)
        self.assertEqual(self.client.post("/manage", json=dict(data, id=key, rules={"later": True})).status_code, 200)
        self.assertEqual(preview()["covers"], ["/book/1"])
        self.user.id = 8
        self.assertEqual(self.client.post("/preview", json=target).status_code, 404)
        self.assertEqual(self.client.get("/smart/1/stored/1").status_code, 404)
        self.assertEqual(self.client.post("/manage", json=dict(data, id=key)).status_code, 404)
        self.assertEqual(self.client.post("/manage", json=dict(target, action="delete")).status_code, 404)
        self.assertEqual(self.client.post("/manage", json=data).status_code, 200)

    def test_personal_sort(self):
        for kind in ("personal-later", "personal-favorite"):
            rules = {"source": {"kind": kind}}
            for order in ("new", "old"):
                response = self.client.post("/preview", json=dict(rules=rules, sort=order))
                self.assertEqual(response.json["covers"], ["/book/1"])
                # The 1.3 query interface only exposes as_scalar().
                legacy = Mock(spec=["as_scalar"])
                legacy.as_scalar.return_value = db.Books.timestamp
                with patch.object(self.sql, "query") as query:
                    query.return_value.filter.return_value.correlate.return_value = legacy
                    self.assertEqual(len(shelf_center._sort(order, rules)), 2)
                    legacy.as_scalar.assert_called_once_with()

    def test_operations(self):
        def change(op, **kwargs):
            data = dict(kind="manual", id=1, action=op)
            data.update(kwargs)
            self.assertTrue(self.client.post("/manage", json=data).json["ok"])

        change("rename", name="Renamed")
        change("duplicate", name="Copied")
        change("home", active=True)
        change("down")
        change("pin", active=False)
        with self.client.application.test_request_context():
            self.assertEqual([i["name"] for i in shelf_center.list_items()], ["Shelf 2", "Renamed", "Copied"])
            self.assertEqual([i["id"] for i in shelf_center.pins()], [2, 4])
        change("delete")
        self.assertEqual(self.sql.query(db.Books).count(), 5)
        self.assertEqual(self.sql.query(ub.BookShelf).filter_by(shelf=1).count(), 0)
        self.assertEqual(self.sql.query(ub.BookShelf).filter_by(shelf=4).one().book_id, 1)
        self.assertEqual(self.sql.query(ub.ShelfArchive).count(), 1)
        change("save", kind="smart", id=None, name="Filter", rules={"favorite": True})
        change("duplicate", kind="smart", name="Copy")
        change("delete", kind="smart")
        self.assertEqual(self.sql.query(ub.SmartShelf).one().name, "Copy")
        self.assertEqual(self.sql.query(ub.ShelfPreference).filter_by(kind="smart").count(), 0)

    def test_invalid(self):
        for rules in (None, {}, [], {"advanced": {"unknown": "x"}}, {"read_state": "all"}, {"favorite": 1},
                      {"advanced": {"include_shelf": ["3"]}}, {"min_pages": -3}):
            self.assertEqual(self.client.post("/manage", json=dict(action="save", name="Test", rules=rules)).status_code, 400)
        self.sql.query(ub.Shelf).filter_by(id=1).update({"is_public": 1})
        self.sql.commit()
        for key in (1, 3):
            self.assertEqual(self.client.post("/manage", json=dict(action="delete", id=key, kind="manual")).status_code, 404)
        self.user.is_anonymous = True
        self.assertEqual(self.client.post("/preview", json={"rules": {"later": True}}).status_code, 403)

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_advanced(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.filters.update(shortentitle=str, get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str,
                           last_modified=str, url_for_other_page=str)
        env.globals.update(_=str, csrf_token=lambda: "synthetic", get_flashed_messages=lambda **kw: [],
                           url_for=lambda endpoint, **kw: "/static/" + kw["filename"] if endpoint == "static" else "/" + endpoint)
        user = dict(id=7, is_authenticated=True, is_anonymous=False, locale="zh_Hant_TW", role_upload=lambda: False,
                    role_admin=lambda: False, role_viewer=lambda: True, check_visibility=lambda _: True, name="Reader")
        shared = dict(instance="Test", title="Search", sidebar=[], page="advsearch",
                      g=dict(user=user, current_theme=1, shelves_access=[], constants=dict(EXTENSIONS_AUDIO=[])))
        editor = env.get_template("smart_shelves.html").render(zh=True, viewer=True, page_counts=False)
        form = env.get_template("search_form.html").render(
            **shared, as_tags=[dict(id="1", name="Blue", label="Blue", group="Color", count=2)],
            as_url="/options", as_personal=None, languages=[], series=[], shelves=[], extensions=[], cc=[])
        values = dict(book_title="Book", include_tag=["1"])
        results = env.get_template("search.html").render(
            **shared, entries=[], advanced_values=values, order="abc", adv_searchterm="Book", query="tab")
        previews = []

        def handle(route):
            path = urlsplit(route.request.url).path
            if path == "/web.smart_options":
                return route.fulfill(body=editor, content_type="text/html")
            if path == "/web.shelf_preview":
                payload = route.request.post_data_json
                previews.append(payload)
                result = self.client.post("/preview", json=payload)
                return route.fulfill(status=result.status_code, body=result.data, content_type="application/json")
            if path == "/results":
                return route.fulfill(body=results, content_type="text/html")
            if path == "/options":
                return route.fulfill(json={"total": 2, "counts": {"1": 2}, "steps": [3, 2]})
            return serve_library(route, form)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 820, "height": 1100}, has_touch=True)
            page.set_default_timeout(5000)
            page.route("**/*", handle)
            page.goto(SITE)
            page.locator("#book_title").fill("Book")
            page.locator(".as-tag[data-tag='1']").click()
            page.locator("[data-smart-form]").click()
            page.wait_for_function("document.querySelector('#smart-editor output')?.textContent.includes('Blue')")
            self.assertEqual(previews[-1]["rules"], {"advanced": values})
            page.goto(SITE + "/results")
            page.locator("[data-smart-save]").click()
            page.wait_for_function("document.querySelector('#smart-editor output')?.textContent.includes('Blue')")
            self.assertEqual(previews[-1], {"rules": {"advanced": values}, "sort": "abc"})
            browser.close()

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_browser(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.globals.update(_=str, url_for=lambda endpoint, **kw: "/" + endpoint)
        editor = env.get_template("smart_shelves.html").render(zh=True, viewer=True, page_counts=True)
        html = library_page(section="author", current=1, params={"stars": "0"}).replace('data-key="7"', 'data-key="1"')
        recorded = []

        def route_request(route):
            path = urlsplit(route.request.url).path
            if path == "/web.smart_options":
                return route.fulfill(body=editor, content_type="text/html")
            if path == "/search.advanced_search_form":
                return route.fulfill(content_type="text/html", body=(
                    '<form id="search"><label>Title<input name="book_title"></label>'
                    '<select name="include_tag" multiple><option value="1">Blue</option></select></form>'))
            if path in ("/web.shelf_preview", "/web.shelf_center_api"):
                data = route.request.post_data_json
                if path.endswith("_api"):
                    recorded.append(data)
                    result = self.client.post("/manage", json=data)
                else:
                    result = self.client.post("/preview", json=data)
                return route.fulfill(status=result.status_code, body=result.data, content_type="application/json")
            return serve_library(route, html)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            for width in (1440, 820, 390):
                page = browser.new_page(viewport={"width": width, "height": 900}, has_touch=width < 900)
                page.set_default_timeout(5000)
                page.route("**/*", route_request)
                page.goto(SITE)
                page.locator("[data-smart-save]").click()
                modal = page.locator("#smart-editor")
                modal.locator("[name=name]").fill("Selection " + str(width))
                modal.locator("summary").click()
                modal.locator("[data-advanced] select").select_option("1")
                modal.locator("[name=home]").check()
                page.wait_for_function("document.querySelector('#smart-editor output').textContent.includes('Blue')")
                self.assertTrue(modal.evaluate("el => el.scrollWidth <= el.clientWidth"))
                modal.locator("[type=submit]").click()
                page.wait_for_url("**/?**")
                self.assertEqual(recorded[-1]["rules"], {"source": {"kind": "author", "id": "1"},
                                                       "advanced": {"include_tag": ["1"]}, "stars": "0"})
                self.assertTrue(recorded[-1]["home"])
                page.close()
            browser.close()
        self.assertEqual([json.loads(row.rules_json)["source"]["id"] for row in self.sql.query(ub.SmartShelf)], [1] * 3)
