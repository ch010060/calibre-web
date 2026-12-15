"""Custom home sections, using isolated accounts and synthetic books."""
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sqlalchemy import text

if __package__:
    from . import test_personal_home as fixture
    from .test_library_controls import SITE, serve_library, sync_playwright
else:
    import test_personal_home as fixture
    from test_library_controls import SITE, serve_library, sync_playwright

from cps import search, shelf_center, smart_filters, ub


class ShelfHomeTest(TestCase):
    def setUp(self):
        self.base = fixture.HomeTest()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.base.engine.update_execution_options(schema_translate_map={"calibre": None})
        self.base.client.application.add_url_rule("/shelf/<int:shelf_id>", "shelf.show_shelf", lambda **kw: "fixture")
        self.smart = ub.SmartShelf(id=4, user_id=1, name="Clouds & Rain",
                                   rules_json='{"advanced":{"book_title":"Invented Book 3"}}')
        self.manual = ub.Shelf(id=4, user_id=1, name="Notes", uuid="notes")
        self.manual_pref = ub.ShelfPreference(user_id=1, kind="manual", reference="notes", home=True)
        self.base.session.add_all([self.smart, self.manual, self.manual_pref])
        self.base.session.commit()
        # The isolated catalog has no attached account store. Mirror its membership table.
        ub.BookShelf.__table__.create(self.base.engine)
        with self.base.engine.begin() as connection:
            connection.execute(text("UPDATE books SET timestamp=datetime(timestamp, 'unixepoch')"))
            connection.execute(ub.BookShelf.__table__.insert(),
                               [dict(shelf=4, book_id=i, order=34 - i) for i in range(1, 34)])
        library = fixture.home.calibre_db
        library.generate_linked_query = lambda column, model: library.session.query(model)
        for module in (shelf_center, search, smart_filters):
            mock = patch.multiple(module, calibre_db=library, config=SimpleNamespace(config_read_column=0))
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(shelf_center, "book_query", wraps=shelf_center.book_query)
        self.queries = mock.start()
        self.addCleanup(mock.stop)

    def test_preview_and_isolation(self):
        data = self.base.payload()
        self.assertEqual(self.queries.call_args.args[0]["kind"], "manual")
        self.assertEqual(set(data["custom"]["smart-4"]), {"kind", "name", "url"})
        self.assertNotIn("smart-4", data["settings"]["order"])
        self.assertEqual([b["id"] for b in data["shelves"]["manual-4"]], list(range(32, 8, -1)))
        self.assertEqual(self.base.payload(uid=2)["custom"], {})
        self.assertEqual(self.base.post("settings", uid=2, settings=data["settings"]).status_code, 400)
        self.assertEqual(self.base.payload("/reading-history")["custom"], {})
        self.assertEqual(self.base.post("refresh").status_code, 200)
        self.assertEqual(self.base.post("similar", id=3).status_code, 200)
        self.assertEqual(self.queries.call_count, 1)
        refreshed = self.base.post("refresh", exclude=list(range(100, 160)))
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(self.queries.call_count, 2)
        self.assertTrue(set(range(9, 33)).isdisjoint(b["id"] for b in refreshed.json["books"]))

    def test_visibility_and_settings(self):
        layout = self.base.payload()["settings"]
        layout["order"].insert(0, "smart-4")
        layout["enabled"].update({"smart-4": True, "manual-4": False})
        self.assertEqual(self.base.post("settings", settings=layout, previous=["manual-4"]).status_code, 200)
        self.assertTrue(self.base.session.query(ub.ShelfPreference).filter_by(kind="smart").one().home)
        self.assertFalse(self.manual_pref.home)
        self.queries.reset_mock()
        data = self.base.post("shelves").json
        self.assertEqual(data["settings"]["order"][0], "smart-4")
        self.assertNotIn("manual-4", data["settings"]["order"])
        self.assertEqual([b["id"] for b in data["shelves"]["smart-4"]], [32, 31, 30, 3])
        self.assertEqual(self.queries.call_count, 1)
        self.manual_pref.home = True
        self.base.session.commit()
        self.assertEqual(self.base.post("settings", settings=layout, previous=["smart-4"]).status_code, 409)
        self.assertEqual(self.base.payload()["settings"]["order"][-1], "manual-4")
        defaults = self.base.payload(uid=2)["settings"]
        self.assertEqual(self.base.post("settings", settings=defaults).status_code, 200)
        self.assertIn("smart-4", self.base.payload()["settings"]["order"])
        reset = self.base.post("settings", settings=defaults, previous=["manual-4", "smart-4"])
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(self.base.payload()["settings"], defaults)

    def test_deleted_and_stale_shelves(self):
        layout = self.base.payload()["settings"]
        layout["order"].append("smart-4")
        layout["enabled"] = {key: key == "smart-4" for key in layout["order"]}
        layout["density"] = "large"
        self.assertEqual(self.base.post("settings", settings=layout).status_code, 200)
        self.smart.rules_json = '{"read_state":"gone"}'
        self.base.session.commit()
        self.assertEqual(self.base.payload()["shelves"]["smart-4"], [])
        self.base.session.delete(self.smart)
        self.base.session.commit()
        saved = self.base.payload()["settings"]
        self.assertNotIn("smart-4", saved["order"])
        self.assertTrue(any(saved["enabled"].values()))
        self.assertEqual(saved["density"], "large")

    @skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_picker_and_reorder(self):
        def serve(route):
            if route.request.url == SITE + "/ajax/personal-home":
                response = self.base.client.post("/ajax/personal-home", json=route.request.post_data_json)
                return route.fulfill(status=response.status_code, json=response.json)
            html = self.base.client.get("/").data if route.request.url == SITE + "/" else ""
            return serve_library(route, html)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport=dict(width=820, height=1100), has_touch=True)
            page.set_default_timeout(5000)
            page.route("**/*", serve)
            page.goto(SITE)
            page.locator(".ph-settings").tap()
            page.locator(".ph-picker select").select_option("smart-4")
            page.locator(".ph-picker button").tap()
            row = page.locator(".ph-order-row").filter(has_text=self.smart.name)
            row.locator("button").first.tap()
            self.assertIn(self.smart.name, page.locator(".ph-order-row").nth(-2).inner_text())
            page.locator(".ph-footer .ph-resume").tap()
            page.locator("[data-kind=smart-4]").wait_for()
            self.assertEqual(page.locator("[data-kind=smart-4] .ph-all").get_attribute("href"), "/smart/stored?book_id=4")
            page.set_viewport_size(dict(width=1440, height=900))
            page.locator(".ph-settings").click()
            row.get_by_role("switch").click()
            page.locator(".ph-footer .ph-resume").click()
            page.locator("[data-kind=smart-4]").wait_for(state="detached")
            self.assertFalse(self.base.session.query(ub.ShelfPreference).filter_by(kind="smart").one().home)
            browser.close()
