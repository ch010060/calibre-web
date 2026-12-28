"""Creator notifications stay independent from progress and book favorites."""
import unittest
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


def center(payload, theme):
    def url_for(endpoint, **kw):
        if endpoint == "web.followed_creators":
            return "/web.followed_creators?account=1"
        return "/static/" + kw["filename"] if endpoint == "static" else "/" + endpoint

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=str, get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str,
                       last_modified=str, url_for_other_page=str)
    env.globals.update(url_for=url_for, _=str, csrf_token=lambda: "csrf", get_flashed_messages=lambda **kw: [])
    user = dict(id=1, is_authenticated=True, is_anonymous=False, locale="zh_Hant_TW", role_upload=lambda: False,
                role_admin=lambda: False, role_viewer=lambda: True, check_visibility=lambda _: True, name="Reader")
    return env.get_template("creator_follows.html").render(
        instance="Calibre-Web", title="收藏作者", page="creator_follows", collection_nav="creators", sidebar=[],
        directory_enabled=True,
        g=dict(user=user, current_theme=theme, shelves_access=[], constants=dict(EXTENSIONS_AUDIO=[])), payload=payload)


def sample():
    items = [dict(book=i, uuid=str(i), title="畫集 " + "長篇" * 20 + str(i), href="/book/" + str(i),
                  cover="/cover/" + str(i), day="2026-12-2" + str(9 - i), seen=i == 3,
                  reasons=["a1", "g1"] if i == 1 else ["a2"]) for i in (1, 2, 3)]
    follows = [dict(key=key, kind="社團" if key.startswith("g") else "作者", name="海岸 " + key, aliases=["另一個名字"],
                    image="/cover/1", background="/cover/2", href="/creators?who=" + key, count=n, unread=n - 1,
                    unseen=1, mode="on", revision="1", followed="2026-12-10", latest="2026-12-26", works=items)
               for key, n in (("a1", 3), ("a2", 8), ("g1", 5))]
    return dict(items=items, follows=follows, unseen=2, suggestions=[], account=1, sync="test",
                endpoint="/web.followed_creators")


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class CreatorCenterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_center(self, payload, theme=1):
        page = self.browser.new_page(viewport=dict(width=1440, height=950))
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])
        html = center(payload, theme)
        self.changes = []

        def serve(route):
            req = route.request
            path = urlsplit(req.url).path
            if path == "/web.personal_shelves_api":
                if req.method == "POST":
                    self.changes.append(req.post_data_json)
                return route.fulfill(json=dict(favorite=[], later=[], reading=[], custom=[], pins=[]))
            if path == "/web.followed_creators":
                if "&keys=" in req.url:
                    return route.fulfill(json={s["key"]: s for s in payload["suggestions"]})
                if req.method == "POST":
                    self.assertEqual(req.headers["x-csrftoken"], "csrf")
                    self.changes.append(req.post_data_json)
                    for x in payload["items"]:
                        if x["uuid"] in self.changes[-1]["seen"]:
                            x["seen"] = True
                    payload["unseen"] = sum(not x["seen"] for x in payload["items"])
                return route.fulfill(json=payload)
            return serve_library(route, html)

        page.route("**/*", serve)
        page.goto(SITE)
        return page

    def test_standard_theme_has_working_subscriptions_and_seen_actions(self):
        page = self.open_center(sample(), theme=0)
        page.locator('.cf-star[aria-pressed="true"]').first.wait_for(state="attached")
        page.locator(".cc-entry .cc-check").first.click()
        page.wait_for_function("document.getElementById('cc-count').textContent === '1'")
        page.click("#cc-all")
        page.wait_for_function("document.getElementById('cc-count').textContent === '0'")
        self.assertEqual(self.changes, [{"seen": ["1"]}, {"seen": ["2"]}])

    def test_unique_arrivals_filters_and_actions(self):
        page = self.open_center(sample())
        self.assertEqual(page.locator(".cc-entry").count(), 3)
        page.click("[data-cc-filter=group]")
        self.assertEqual(page.locator(".cc-entry:visible").count(), 1)
        self.assertEqual(page.locator(".cc-date:visible").count(), 1)
        self.assertEqual(page.locator(".cc-entry:visible .cc-reasons a").count(), 2)
        page.click(".cc-entry:visible [data-personal-kind=later]")
        page.click(".cc-entry:visible [data-personal-kind=favorite]")
        page.click(".cc-entry:visible .cc-check")
        page.wait_for_function("document.getElementById('cc-count').textContent === '1'")
        page.click("#cc-all")
        page.wait_for_function("document.getElementById('cc-count').textContent === '0'")
        self.assertEqual([x.get("kind") for x in self.changes[:2]], ["later", "favorite"])
        self.assertEqual(self.changes[2:], [{"seen": ["1"]}, {"seen": ["2"]}])
        page.click("[data-cc-filter=unseen]")
        self.assertTrue(page.locator("#cc-no-items").is_visible())

    def test_density_sort_and_small_containers(self):
        page = self.open_center(sample())
        for width in (1920, 1366, 1024, 393, 320):
            page.set_viewport_size(dict(width=width, height=850))
            self.assertTrue(page.locator(".cc-scene").first.evaluate(
                "e => e.clientWidth === e.closest('#cc-hero').clientWidth"), width)
            for tab in ("feed", "authors", "groups"):
                page.click("[data-cc-tab=" + tab + "]")
                for _ in range(2):
                    page.click("#cc-density")
                    self.assertTrue(page.locator("#creator-center").evaluate("""e =>
                        [e, ...e.querySelectorAll('.cc-entry,.cc-actions,.cc-profile,.cc-slide,.cc-tabs')]
                        .every(el => el.scrollWidth <= el.clientWidth + 1)"""), (width, tab))
        page.click("[data-cc-tab=authors]")
        page.select_option("#cc-sort", "count")
        self.assertIn("a2", page.locator(".cc-card:visible").first.inner_text())
        self.assertIn("另一個名字", page.locator(".cc-card:visible").first.inner_text())
        page.click("#cc-density")
        page.reload()
        self.assertTrue(page.locator("#creator-center.cc-compact").is_visible())
        self.assertEqual(page.locator(".cc-card:visible").count(), 2)
        self.assertTrue(page.locator("#cc-density .icon-grid path").is_visible())

    def test_silent_initial_state(self):
        data = sample()
        suggestion = dict(data['follows'][0], reason="一篇短篇", mode="off")
        page = self.open_center(dict(data, items=[], follows=[], unseen=0, suggestions=[suggestion]))
        self.assertTrue(page.locator("#cc-no-items").is_visible())
        self.assertTrue(page.locator("#cc-all").is_hidden())
        page.locator('.cc-suggest .cf-star[aria-pressed="false"]').wait_for()
        self.assertIn(suggestion["reason"], page.locator(".cc-suggest").inner_text())
        self.assertEqual(self.changes, [])
