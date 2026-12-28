"""Render the collection template and drive its real APIs against isolated SQLite."""
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from . import test_collections_view as fixture
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    import test_collections_view as fixture
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright

from cps import collections_view, shelf_groups, shelf_center, ub, web


def template(name, **context):
    from flask import url_for

    def path(endpoint, **kw):
        if endpoint == "static":
            return "/static/" + kw["filename"]
        if endpoint in ("web.shelf_center", "web.collection_groups", "web.collection_queue",
                        "web.favorite_gallery", "web.read_book", "web.show_book"):
            return url_for(endpoint, **kw)
        return "/" + endpoint

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=str, get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str,
                       last_modified=str, url_for_other_page=str)
    env.globals.update(url_for=path, _=str, csrf_token=lambda: "test", get_flashed_messages=lambda **kw: [])
    user = dict(id=1, is_authenticated=True, is_anonymous=False, locale="zh_Hant_TW", role_upload=lambda: False,
                role_admin=lambda: False, role_viewer=lambda: True, check_visibility=lambda _: True, name="Reader")
    return env.get_template(name).render(instance="Calibre-Web", sidebar=[],
        g=dict(user=user, current_theme=1, shelves_access=[], constants=dict(EXTENSIONS_AUDIO=[])), **context)


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class CollectionUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)

    def setUp(self):
        base = fixture.CollectionsViewTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.client, self.sql = base.client, base.sql
        self.client.application.add_url_rule("/groups", "web.collection_groups", web.collection_groups, methods=["POST"])
        self.sql.add(ub.Shelf(name="Private", user_id=1, is_public=0))
        self.sql.commit()
        for mock in (patch.object(collections_view, "render_title_template", template),
                     patch.object(shelf_groups, "calibre_db", collections_view.calibre_db),
                     patch.object(shelf_center, "calibre_db", collections_view.calibre_db)):
            mock.start()
            self.addCleanup(mock.stop)
        self.errors = []

    def serve(self, route):
        req = route.request
        url = urlsplit(req.url)
        if url.path == "/shelves":
            response = self.client.get(url.path + "?" + url.query)
            return route.fulfill(body=response.data, content_type="text/html", status=response.status_code)
        if url.path in ("/groups", "/queue"):
            self.assertEqual(req.headers["x-csrftoken"], "test")
            result = self.client.post(url.path, json=req.post_data_json)
            return route.fulfill(body=result.data, status=result.status_code, content_type=result.content_type)
        if url.path == "/web.personal_shelves_api":
            rows = collections_view.personal_shelves.ids(1)
            return route.fulfill(json=dict(**rows, reading=[], custom=[dict(id=1, count=0)]))
        if url.path.startswith("/read/"):
            return route.fulfill(content_type="text/html", body="""
              <script src="/static/js/reading-source.js" data-account="1"></script>
              <button onclick="CalibreReadingSource.back()">Back</button>""")
        return serve_library(route, "")

    def test_stream_suspends_while_picking_books(self):
        browser = self.pw.chromium.launch(channel="chrome", headless=True)
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.route("**/*", self.serve)
        with patch.object(collections_view.config, "config_books_per_page", 2):
            page.goto(SITE + "/shelves?tab=later")
            page.wait_for_selector(".co-lines[data-stream-next]")
            page.locator(".col-sm-10:has(#collections)").evaluate("""p => {
                p.scrollTop = p.scrollHeight;
                p.dispatchEvent(new WheelEvent('wheel', {deltaY: 50}));
            }""")
            page.wait_for_selector(".co-lines article:nth-child(3)")
            page.click("[data-op=batch]")
            self.assertEqual(page.locator(".co-lines[data-stream-next]").count(), 0)
            self.assertEqual(page.locator(".co-lines article").count(), 2)
            page.click("[data-op=batch]")
            page.wait_for_selector(".co-lines[data-stream-next]")

    def test_duplicate_sidebar_and_grid_covers_share_the_largest_visible_tier(self):
        browser = self.pw.chromium.launch(channel="chrome", headless=True)
        self.addCleanup(browser.close)
        page = browser.new_page(viewport=dict(width=3840, height=2160))
        page.set_default_timeout(5000)
        page.route("**/*", self.serve)
        page.goto(SITE + "/shelves?tab=favorite")
        page.evaluate("""() => {
            const poster = document.querySelector('.co-poster img');
            const small = document.createElement('img');
            small.style.cssText = 'position:fixed;top:100px;left:100px;width:44px;height:66px';
            small.dataset.jacket = poster.dataset.jacket = '/cover/123/lg?c=v';
            poster.removeAttribute('src');
            poster.before(small);
            resetJackets();
        }""")
        page.wait_for_function("""() => [...document.querySelectorAll('img[data-jacket="/cover/123/lg?c=v"]')]
            .filter(i => i.naturalWidth && i.currentSrc.endsWith('/cover/123/md?c=v')).length === 2""")
        requests = page.evaluate("""() => performance.getEntriesByType('resource')
            .filter(e => e.name.includes('/cover/123/')).map(e => new URL(e.name).pathname)""")
        self.assertEqual(requests, ['/cover/123/md'])

    def run_flow(self, browser):
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.route("**/*", self.serve)
        for tab in ("favorite", "later"):
            page.goto(SITE + "/shelves?tab=" + tab)
            page.wait_for_selector("#collections article")
            for w, h in ((3840, 2160), (1440, 960), (1024, 1366), (844, 390), (375, 812), (402, 874)):
                page.set_viewport_size(dict(width=w, height=h))
                if w == 3840 and tab == "favorite":
                    poster = page.locator(".co-cards .co-poster").first
                    self.assertTrue(poster.evaluate("""p => p.clientWidth > 195 && p.clientWidth < 300 &&
                        p.querySelector('img').clientWidth === p.clientWidth"""))
                self.assertTrue(page.evaluate("""[document.documentElement, document.querySelector('#collections'),
                    ...document.querySelectorAll('#collections article')].every(n=>n.scrollWidth<=n.clientWidth+2)"""),
                                (tab, w))
        page.evaluate("""() => {
            const list = location.href;
            history.replaceState({comicImmersive: {}}, "", "/read/6/cbz");
            document.dispatchEvent(new Event("visibilitychange"));
            history.replaceState(null, "", list);
            document.querySelector('#collections article').remove();
            window.dispatchEvent(new Event('calibre-comic-return'));
        }""")
        page.wait_for_selector('article[data-id="6"] [data-comic-gallery]')
        page.click('[data-id="4"] [data-op="pin"]')
        page.wait_for_selector('article:first-child[data-id="4"].co-pinned')
        page.click('[data-id="6"] [aria-label^="下移"]')
        page.wait_for_selector('article:nth-child(3)[data-id="6"]')
        page.click('[data-op="batch"]')
        page.click('[data-id="1"] [data-pick]')
        page.click('[data-id="2"] [data-pick]')
        page.click('.co-batch [data-op="group"]')
        page.check('.co-groups input')
        page.click('[data-op="save"]')
        page.wait_for_selector('#collections:not(.co-selecting)')
        page.locator(".co-poster img").first.scroll_into_view_if_needed()
        page.wait_for_function("() => document.querySelector('.co-poster img').naturalWidth > 0")
        self.assertEqual({r.book_id for r in self.sql.query(ub.BookShelf)}, {1, 2})
        page.click('[data-op="batch"]')
        page.click('[data-id="1"] [data-pick]')
        page.click('.co-batch [data-op="remove"]')
        page.wait_for_selector('[data-id="1"]', state="detached")
        page.click('#co-toast button')
        page.wait_for_selector('[data-id="1"]')
        page.click('.co-tools .co-primary')
        page.wait_for_url("**/read/4/cbz")
        self.assertEqual(page.evaluate('CalibreReadingSource.current(4).ids'), [4, 6, 3, 2, 1])
        page.click("button")
        page.wait_for_url("**/shelves?tab=later")
        self.assertFalse(self.errors)

    def test_chrome(self):
        self.run_flow(self.pw.chromium.launch(channel="chrome"))

    def test_webkit(self):
        self.run_flow(self.pw.webkit.launch())
