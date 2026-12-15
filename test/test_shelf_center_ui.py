"""Synthetic shelf manager tests. Manual and smart IDs overlap by design."""
import unittest
from itertools import cycle, islice
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


def center_page(items, editor=False):
    def url_for(endpoint, **kwargs):
        if endpoint == "static":
            return "/static/" + kwargs["filename"]
        return "/" + endpoint + ("?new=1" if kwargs.get("new") else "")

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=str, get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str,
                       last_modified=str, url_for_other_page=str)
    env.globals.update(url_for=url_for, _=str, csrf_token=lambda: "test", get_flashed_messages=lambda **kw: [])
    if editor:
        return env.get_template("smart_shelves.html").render(zh=True, viewer=True, page_counts=True)
    user = dict(id=1, is_authenticated=True, is_anonymous=False, locale="zh_Hant_TW", role_upload=lambda: False,
                role_admin=lambda: False, role_viewer=lambda: True, check_visibility=lambda _: True, name="Reader")
    return env.get_template("shelf_center.html").render(
        instance="Calibre-Web", title="Shelves", sidebar=[], page="shelf_center",
        g=dict(user=user, current_theme=1, shelves_access=[], constants=dict(EXTENSIONS_AUDIO=[])),
        payload=dict(items=items, create="/create", api="/manage", preview="/preview")
    )


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ShelfCenterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_center(self, count=4, width=1440, create=False):
        page = self.browser.new_page(viewport=dict(width=width, height=900), has_touch=width < 1000)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])
        self.changes, self.previews = [], []
        items = [
            dict(kind=kind, id=i // 2 + 1, name=("建築攝影" if i % 2 else "城市散步") + str(i),
                 url=f"/{kind}/{i // 2 + 1}", summary="城市 · 夜景" if i % 2 else "",
                 sort="abc", rules={"quick": "夜景"} if i % 2 else {}, home=i == 0, pinned=i < 2)
            for i, kind in enumerate(islice(cycle(("manual", "smart")), count))
        ]

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                return route.fulfill(body=center_page(items), content_type="text/html")
            if path == "/web.smart_options":
                return route.fulfill(body=center_page(items, editor=True), content_type="text/html")
            if path == "/web.personal_shelves_api":
                return route.fulfill(json=dict(favorite=[], later=[], reading=[], custom=[],
                                               pins=[item for item in items if item["pinned"]]))
            if path in ("/manage", "/preview", "/web.shelf_center_api", "/web.shelf_preview"):
                self.assertEqual(route.request.headers["x-csrftoken"], "test")
                data = route.request.post_data_json
                if path in ("/preview", "/web.shelf_preview"):
                    self.previews.append(data)
                    return route.fulfill(json=dict(count=6, summary="夜景", covers=[f"/cover/{i}" for i in range(4)]))
                self.changes.append(data)
                if data["action"] == "pin":
                    for item in items:
                        if item["id"] == data["id"] and item["kind"] == data["kind"]:
                            item["pinned"] = data["active"]
                if data.get("name") == "conflict":
                    return route.fulfill(status=409, json=dict(ok=False))
                return route.fulfill(json=dict(ok=True))
            return serve_library(route, "")

        page.route("**/*", serve)
        page.goto(SITE + ("?new=1" if create else ""))
        if count:
            page.locator(".sc-count:not(:empty)").first.wait_for()
        return page

    def test_pin_and_manage(self):
        page = self.open_center(count=60)
        self.assertLess(len(self.previews), 60)
        page.locator("#nav_smart-1").wait_for(state="attached")
        self.assertEqual(page.locator("#nav_shelf-1 a").get_attribute("href"), "/manual/1")
        page.locator("[data-show=smart]").click()
        self.assertEqual(page.locator(".sc-card:visible").count(), 30)
        card = page.locator(".sc-card:visible").first
        self.assertEqual(card.locator(".sc-stack img").count(), 4)
        card.locator("[data-pin]").click()
        page.locator("#nav_smart-1").wait_for(state="detached")
        self.assertEqual(self.changes[-1], dict(action="pin", kind="smart", id=1, active=False))
        card.locator(".sc-link").click(button="right")
        page.locator("[data-op=home]").click()
        page.locator("[data-op=home][aria-pressed=true]").wait_for()
        self.assertTrue(card.locator(".sc-home").is_visible())
        page.locator("[data-op=edit]").click()
        self.assertEqual(page.input_value("#smart-editor [name=quick]"), "夜景")
        self.assertFalse(page.is_checked("#smart-editor [name=pinned]"))
        self.assertTrue(page.is_checked("#smart-editor [name=home]"))
        with page.expect_navigation():
            page.locator("#smart-editor [type=submit]").click()
        self.assertEqual(self.changes[-1]["id"], 1)
        self.assertEqual(self.changes[-1]["rules"], {"quick": "夜景"})

    def test_empty_create(self):
        page = self.open_center(count=0, create=True, width=390)
        self.assertTrue(page.locator("#sc-empty").is_visible())
        self.assertNotIn("new=1", page.url)
        self.assertEqual(page.locator("#sc-picker a").get_attribute("href"), "/create")
        page.keyboard.press("Escape")
        page.locator("#sc-create").tap()
        page.locator("#sc-new-smart").tap()
        self.assertEqual(page.input_value("#smart-editor [name=name]"), "")
        self.assertTrue(page.locator("#smart-editor [type=submit]").is_disabled())
        self.assertFalse(self.previews)
        page.fill("#smart-editor [name=name]", "城市建築")
        page.fill("#smart-editor [name=quick]", "建築")
        with page.expect_navigation():
            page.locator("#smart-editor [type=submit]").tap()
        self.assertNotIn("id", self.changes[-1])
        self.assertEqual(self.changes[-1]["rules"], {"quick": "建築"})

    def test_pins_and_sidebar(self):
        page = self.open_center()
        page.locator("#nav_smart-1").wait_for()
        page.locator(".ls-personal summary").click()
        self.assertFalse(page.locator("#nav_smart-1").is_visible())
        page.locator(".ls-personal summary").click()
        self.assertEqual(page.locator(".ls-heading").get_attribute("href"), "/web.shelf_center")
        self.assertEqual(page.locator(".ls-create").get_attribute("href"), "/web.shelf_center?new=1")
        page.evaluate("""document.dispatchEvent(new CustomEvent("personal-shelves", {detail: {
            favorite: [], later: [], reading: [], custom: [{id: 1, count: 9}]
        }}))""")
        self.assertEqual(page.locator("#nav_smart-1").count(), 0)
        self.assertEqual(page.locator("#nav_shelf-1 small").inner_text(), "9")

    def test_sort_and_delete(self):
        page = self.open_center()
        page.locator("[data-manage]").first.click()
        self.assertFalse(page.locator("[data-op=edit]").is_visible())
        self.assertTrue(page.locator("[data-op=up]").is_disabled())
        page.locator("[data-op=down]").click()
        page.locator("[data-op=up]:enabled").wait_for()
        self.assertEqual(page.locator(".sc-card").first.get_attribute("data-kind"), "smart")
        page.locator("[data-op=delete]").click()
        self.assertEqual(len(self.changes), 1)
        page.locator("#sc-editor [data-close]").click()
        page.locator("[data-manage]").first.click()
        page.locator("[data-op=delete]").click()
        with page.expect_navigation():
            page.locator("#sc-editor [type=submit]").click()
        self.assertEqual(self.changes[-1], dict(action="delete", kind="smart", id=1))

    def test_touch(self):
        page = self.open_center(width=834)
        link = page.locator(".sc-link").first
        link.dispatch_event("pointerdown", dict(pointerType="touch", isPrimary=True))
        page.locator("#sc-actions").wait_for()
        link.dispatch_event("click")
        self.assertTrue(page.locator("#sc-actions").is_visible())
        page.locator("[data-op=rename]").tap()
        page.fill("#sc-editor input", "conflict")
        page.locator("#sc-editor button[type=submit]").tap()
        page.locator("#sc-editor [role=alert]").wait_for()
        self.assertIn("已有同名書架", page.locator("#sc-editor [role=alert]").inner_text())
        self.assertEqual(self.changes[-1], dict(action="rename", kind="manual", id=1, name="conflict"))
        page.keyboard.press("Escape")
        page.locator("[data-manage]").first.tap()
        page.locator("[data-op=duplicate]").tap()
        page.fill("#sc-editor input", "  Copy  ")
        with page.expect_navigation():
            page.locator("#sc-editor button[type=submit]").tap()
        self.assertEqual(self.changes[-1], dict(action="duplicate", kind="manual", id=1, name="Copy"))
        for width in [834, 390, 320]:
            page.set_viewport_size(dict(width=width, height=900))
            self.assertTrue(page.locator("#shelf-center").evaluate("e => e.scrollWidth <= e.clientWidth"))
