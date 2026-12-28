"""Book-local gallery tags. No external library, browser requests or reader state."""
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from . import test_advanced_preferences as fixture
else:
    import test_advanced_preferences as fixture

from cps import advanced_preferences as prefs, db, search, ub

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1] / "cps"


class GalleryTagsTest(unittest.TestCase):
    def setUp(self):
        self.base = fixture.AdvancedTest()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.rows = self.base.sql.query(db.Tags).filter(db.Tags.id != 2).order_by(db.Tags.id).all()

    def configured(self):
        self.base.action("settings", revision="0", pins=["4", "3"], scope="name", fold=True,
                         rules=[dict(text=s, enabled=True) for s in ("翻譯", "漢化組")])
        with patch.object(prefs, "catalog", side_effect=AssertionError("must not scan the library")):
            return prefs.gallery_tags(self.rows)

    def test_projection_is_local_read_only_and_uses_current_preferences(self):
        self.assertEqual(prefs.gallery_tags(self.rows)["tags"][0]["id"], "3")
        self.assertFalse(self.base.sql.query(ub.AdvancedPreferences).count())
        state = self.configured()
        self.assertEqual(set(state), {"revision", "tags"})
        tags = state["tags"]
        self.assertEqual([tag["id"] for tag in tags], ["4", "3", "1", "5", "6", "7"])
        self.assertEqual([tag["id"] for tag in tags if tag["hidden"]], ["5", "6"])
        self.assertEqual(tags[0], dict(id="4", group="角色", label="Blue", hidden=False, pinned=True))
        self.assertEqual(tags[-1]["label"], "Work:Name")
        self.base.user.is_anonymous = True
        self.assertIsNone(prefs.gallery_tags(self.rows))

    def test_count_save_and_replay_criteria(self):
        revision = self.configured()["revision"]
        query = dict(include_tag=["1"], exclude_tag=["4"])
        self.assertEqual(self.base.action("counts", values=query)["total"], 1)
        result = self.base.action("save", name="Example", values=query, pinned=False, revision=revision)
        self.base.action("save", 409, name="Other", values=query, pinned=False, revision=revision)
        key = result["personal"]["presets"][0]["id"]
        self.assertEqual(self.base.action("load", id=key)["values"], query)
        self.base.user.id = 8
        self.base.action("load", 400, id=key)

    def test_old_gallery_cannot_write_another_accounts_presets_or_history(self):
        client = self.base.client
        client.application.add_url_rule("/advsearch", "gallery", search.advanced_search.__wrapped__, methods=["POST"])
        values = dict(include_tag=["1"])
        response = client.post("/options?account=7", json=dict(action="counts", values=values))
        self.assertEqual(response.get_json()["total"], 2)
        self.base.user.id = 8
        data = dict(action="save", values=values, name="Example", revision="0", pinned=False)
        self.assertEqual(client.post("/options?account=7", json=data).status_code, 403)
        self.assertEqual(client.post("/advsearch?account=7", data=values).status_code, 403)
        self.assertFalse(self.base.sql.query(ub.AdvancedPreferences).count())
        self.assertFalse(self.base.sql.query(ub.SearchSnapshot).count())

    def markup(self):
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        data = dict(gallery_tags=self.configured(), gallery_summary={}, gallery_reader="cbz",
                    entry=dict(id=1, tags=self.rows, languages=[]), g=dict(user=self.base.user),
                    chinese=True, _=str, url_for=lambda key, **args: "/" + args.get("filename", key) +
                    ("?account=" + str(args["account"]) if "account" in args else ""))
        hub = env.get_template("gallery_hub.html").render(**data)
        detail = (ROOT / "templates/detail.html").read_text()
        tags = detail[detail.index('<div class="tags">'):].split("</div>", 1)[0] + "</div>"
        links = env.from_string(tags).render(**data)
        return """<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
            <meta name="personal-shelves-url" data-csrf="test-token">
            <link rel="stylesheet" href="/css/libs/bootstrap.min.css">
            <link rel="stylesheet" href="/css/gallery-tags.css">
            <script defer src="/js/gallery-tags.js"></script>
            <body>""" + hub + links + """<script>
            document.addEventListener("DOMContentLoaded", () => {
                document.getElementById("gallery-hub").hidden = false;
                const geometry = () => Array.from(document.querySelectorAll("#gallery-tags, #gallery-tags .gt-tag"),
                    tag => tag.getBoundingClientRect().toJSON());
                window.initialTags = geometry();
                window.initGalleryTags();
                window.initGalleryTags();
                window.interactiveTags = geometry();
            });
            </script></body></html>"""

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_pending_only_gallery_accept_undo_and_search(self):
        self.rows = []
        item = dict(id="2", label="夏日", group="場景", hidden=False, pinned=False, ai="pending", version="p1")
        state = dict(revision="0", tags=[item], ai_url="/change?account=7", can_edit=True)
        with patch.object(self, "configured", return_value=state):
            markup = self.markup()
        actions, posts = [], []

        def route_request(route):
            req = route.request
            path = urlsplit(req.url).path
            if path == "/book":
                return route.fulfill(content_type="text/html", body=markup)
            if path == "/search.advanced_options":
                self.assertEqual(req.post_data_json, {"action": "counts", "values": {"ai_tags": "1"}})
                return route.fulfill(json={"counts": {"2": 7}})
            if path == "/change":
                self.assertEqual(req.headers["x-csrftoken"], "test-token")
                body = req.post_data_json
                self.assertEqual((body["id"], body["version"]), (item["id"], item["version"]))
                actions.append(body["action"])
                if len(actions) == 1:
                    return route.fulfill(status=503, json={})
                if len(actions) == 2:
                    item.update(version="p2")
                    return route.fulfill(status=409, json=state)
                item.update(ai="accepted" if actions[-1] == "accept" else "pending", version=str(len(actions)))
                return route.fulfill(json=state)
            if path == "/search.advanced_search":
                posts.append(parse_qs(req.post_data))
                return route.fulfill(content_type="text/html", body="Submitted")
            return route.fulfill(path=ROOT / "static" / path.lstrip("/"))

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(has_touch=True, viewport=dict(width=320, height=680))
            page.set_default_timeout(3500)
            page.route("**/*", route_request)
            page.goto("https://gallery.test/book")
            chip = page.locator("#gallery-tags .gt-ai")
            expect(chip).to_have_text("夏日")
            expect(chip).to_have_css("border-top-style", "dashed")
            expect(page.locator(".gt-tools strong")).to_have_text("標籤")
            expect(page.locator(".gt-all")).to_have_text("分組")
            expect(page.locator(".gt-combine")).to_be_disabled()
            before = chip.bounding_box()
            chip.tap()
            expect(page.locator(".gt-feedback")).to_contain_text("無法更新")
            chip.tap()
            expect(page.locator(".gt-feedback")).to_contain_text("已變更")
            chip.press("Enter")
            expect(chip).to_have_css("background-color", "rgb(50, 79, 72)")
            self.assertEqual(chip.bounding_box(), before)
            expect(page.locator(".gt-combine")).to_be_enabled()
            page.locator(".gt-undo").tap()
            expect(chip).to_have_css("border-top-style", "dashed")
            page.locator(".gt-all").tap()
            grouped = page.locator(".gt-groups .gt-ai")
            expect(grouped).to_have_css("border-top-style", "dashed")
            expect(grouped.locator("small")).to_have_count(0)
            expect(page.locator(".gt-foot .gt-primary")).to_be_disabled()
            grouped.tap()
            expect(grouped.locator("small")).to_have_text("7")
            expect(chip).to_have_css("border-top-style", "solid")
            page.locator(".gt-foot .gt-undo").tap()
            expect(grouped).to_have_css("border-top-style", "dashed")
            expect(chip).to_have_css("border-top-style", "dashed")
            grouped.press("Enter")
            expect(grouped.locator("small")).to_have_text("7")
            page.locator(".gt-foot .gt-primary").tap()
            expect(grouped).to_have_attribute("aria-pressed", "false")
            page.locator(".gt-close").tap()
            expect(page.locator(".gt-all")).to_be_focused()
            expect(chip).to_have_css("border-top-style", "solid")
            self.assertFalse(posts)
            chip.tap()
            page.wait_for_url("**/search.advanced_search?account=7")
            self.assertEqual(actions, ["accept", "accept", "accept", "undo", "accept", "undo", "accept"])
            self.assertEqual(posts, [dict(include_tag=["2"], ai_tags=["1"], csrf_token=["test-token"])])
            browser.close()

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_mixed_rows_and_pending_permissions(self):
        state = self.configured()
        state.update(ai_url="/change?account=7", can_edit=True)
        long_label = "Cloud" * 24
        state["tags"].extend([
            dict(id="8", label="Bluebird", group="場景", ai="accepted", version="v1"),
            dict(id="9", label=long_label, group="場景", ai="pending", version="v2"),
            dict(id="10", label="Hidden", group="場景", ai="pending", hidden=True, version="v3"),
        ])
        requests = []

        def route_request(route):
            path = urlsplit(route.request.url).path
            if path == "/book":
                return route.fulfill(content_type="text/html", body=markup)
            if path == "/search.advanced_options":
                requests.append(route.request.post_data_json)
                return route.fulfill(json={"counts": {"8": 6}, "total": 6})
            return route.fulfill(path=ROOT / "static" / path.lstrip("/"))

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(has_touch=True, viewport=dict(width=320, height=680))
            page.route("**/*", route_request)
            for editable in (True, False):
                state["can_edit"] = editable
                with patch.object(self, "configured", return_value=state):
                    markup = self.markup()
                requests.clear()
                root = page.locator("#gallery-tags")
                for width in (1440, 820, 393, 320):
                    page.set_viewport_size(dict(width=width, height=800))
                    page.goto("https://gallery.test/book")
                    expect(root.locator(".gt-chips a")).to_have_count(6)
                    expect(root.locator(".gt-suggestions button")).to_have_text(
                        ["場景:Bluebird", long_label, "Hidden"] if editable else ["場景:Bluebird"])
                    self.assertEqual(page.evaluate("initialTags"), page.evaluate("interactiveTags"))
                    self.assertTrue(root.evaluate("node => node.scrollWidth <= node.clientWidth"))
                    self.assertTrue(root.locator(".gt-tag").evaluate_all("""chips => chips.every(c =>
                        c.offsetWidth && c.scrollWidth <= c.clientWidth && c.scrollHeight <= c.clientHeight)"""))
                    self.assertLess(root.locator(".gt-chips a").first.bounding_box()["width"], 140)
                self.assertFalse(requests)
                root.locator(".gt-all").tap()
                expect(page.locator(".gt-groups .gt-pending")).to_have_count(2 if editable else 0)
                expect(page.locator(".gt-groups .gt-ai small")).to_have_text("6")
                page.locator(".gt-foot .gt-primary").tap()
                expect(page.locator(".gt-groups .gt-pending")).to_have_count(0)
                expect(page.locator(".gt-groups .gt-tag")).to_have_count(7)
                page.locator(".gt-groups .gt-ai").tap()
                expect(page.locator(".gt-foot .gt-primary")).to_have_text("查看 6 本結果")
                self.assertEqual(requests[-1]["values"], dict(ai_tags="1", include_tag=["8"]))
            browser.close()

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_touch_dialog_and_immersive_submission(self):
        markup = self.markup()
        actions, posts, errors = [], [], []

        def route_request(route):
            req = route.request
            path = urlsplit(req.url).path
            if path == "/":
                return route.fulfill(content_type="text/html", body='<iframe width="320" height="680" src="/book"></iframe>')
            if path == "/book":
                return route.fulfill(content_type="text/html", body=markup)
            if path in ("/css/libs/bootstrap.min.css", "/css/gallery-tags.css", "/js/gallery-tags.js"):
                return route.fulfill(path=ROOT / "static" / path.lstrip("/"))
            if path == "/search.advanced_options":
                self.assertEqual(urlsplit(req.url).query, "account=7")
                self.assertEqual(req.headers["x-csrftoken"], "test-token")
                actions.append(req.post_data_json["action"])
                return route.fulfill(json=self.base.action(**req.post_data_json))
            if path == "/search.advanced_search":
                self.assertEqual(urlsplit(req.url).query, "account=7")
                posts.append(parse_qs(req.post_data))
                return route.fulfill(content_type="text/html", body="Submitted")
            return route.fulfill(content_type="text/javascript", body="")

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(has_touch=True, viewport=dict(width=390, height=844))
            page.set_default_timeout(3500)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route("**/*", route_request)
            page.goto("https://gallery.test/")
            frame = page.frame_locator("iframe")
            labels = [row.name.split(":")[-1] for row in self.rows if row.id in (5, 6)]
            self.assertEqual(frame.locator(".gt-chips a").all_text_contents(),
                             ["角色:Blue", "Bluebird", "未分組:Blue", *labels, "Work:Name"])
            self.assertTrue(frame.locator(".gt-chips a").evaluate_all("""chips => chips.every(c =>
                c.offsetWidth && c.scrollWidth <= c.clientWidth && c.getBoundingClientRect().right <= innerWidth)"""))
            self.assertFalse(actions or posts)
            frame.locator(".gt-all").tap()
            expect(frame.locator('[data-tag="1"] small')).to_have_text("2")
            self.assertEqual(frame.locator(".gt-groups a").count(), 6)
            frame.locator(".gt-foot .gt-primary").tap()
            frame.locator('[data-tag="1"]').press("Space")
            expect(frame.locator('[data-tag="1"]')).to_be_focused()
            frame.locator(".gt-clear").tap()
            expect(frame.locator('[data-tag="1"]')).to_have_attribute("aria-pressed", "false")
            frame.locator('[data-tag="1"]').press("Space")
            frame.locator('[data-tag="4"]').tap()
            frame.locator(".gt-modes button:last-child").tap()
            frame.locator('[data-tag="4"]').tap()
            submit = frame.locator(".gt-foot .gt-primary")
            expect(submit).to_have_text("查看 1 本結果")
            self.assertTrue(frame.locator(".gt-dialog").evaluate("d => d.scrollWidth <= d.clientWidth"))
            frame.locator(".gt-save").tap()
            frame.locator(".gt-editor input").fill("Example")
            frame.locator(".gt-editor button").tap()
            expect(frame.locator(".gt-status")).to_have_text("已儲存至進階搜尋")
            self.assertEqual(set(actions), {"counts", "save"})
            self.assertFalse(posts)
            submit.tap()
            page.wait_for_url("**/search.advanced_search?account=7")
            self.assertEqual(posts, [dict(include_tag=["1"], exclude_tag=["4"], csrf_token=["test-token"])])
            state = prefs.gallery_tags(self.rows)
            state.update(ai_url="/change?account=7", can_edit=True)
            with patch.object(self, "configured", return_value=state):
                markup = self.markup()
            page.goto("https://gallery.test/")
            frame.locator(".gt-all").tap()
            manual = frame.locator('.gt-groups [data-tag="1"]')
            expect(manual.locator("small")).to_have_text("2")
            expect(frame.locator(".gt-groups .gt-ai")).to_have_count(0)
            manual.tap()
            page.wait_for_url("**/search.advanced_search?account=7")
            self.assertEqual(posts[-1], dict(include_tag=["1"], ai_tags=["1"], csrf_token=["test-token"]))
            self.assertFalse(errors)
            browser.close()
