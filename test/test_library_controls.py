"""Book list controls rendered with the production templates and isolated data."""
import runpy
import unittest
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from jinja2 import Environment, FileSystemLoader
from PIL import Image

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1] / "cps"
# Importing cps itself starts services. Use the real standalone pagination class.
Pagination = runpy.run_path(str(ROOT / "pagination.py"))["Pagination"]
SITE = "http://library.test"


def library_page(section="newest", order="new", current=36, total=6928, theme=1,
                 admin=True, locale="zh_Hant_TW", title="書籍", books=None, relevance=False):
    def url_for(endpoint, **values):
        if endpoint == "static":
            return "/static/" + values["filename"]
        if endpoint == "web.get_cover":
            return f"/cover/{values['book_id']}"
        if endpoint == "web.show_book":
            return f"/book/{values['book_id']}"
        if endpoint == "web.books_list":
            if "query" in values:
                return f"/{values['data']}/{values['sort_param']}?" + urlencode({"query": values["query"]})
            return f"/{values['data']}/{values['sort_param']}/{values.get('book_id', 1)}"
        return "/" + endpoint

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=lambda text, length=20: text[:length], last_modified=lambda book: 1,
                       get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str,
                       formatseriesindex=str,
                       url_for_other_page=lambda n: f"/{section}/{order}/7/{n}?query=sea%20sky&ai=1")
    labels = {"Home": "首頁", "Back": "返回", "Browse": "瀏覽", "Shelves": "書架",
              "Advanced Search": "進階搜尋", "AI Lucky": "AI 好手氣", "Account": "帳號",
              "Toggle Navigation": "切換側欄", "Create a Shelf": "建立書架", "About": "關於"}
    translate = (lambda text: labels.get(text, text)) if locale == "zh_Hant_TW" else str
    env.globals.update(url_for=url_for, _=translate, csrf_token=lambda: "", get_flashed_messages=lambda **kw: [])
    user = dict(is_authenticated=True, is_anonymous=False, locale=locale, role_upload=lambda: False,
                role_admin=lambda: admin, show_detail_random=lambda: False,
                check_visibility=lambda _: True, name="Reader", shelf=dict(all=lambda: []))
    sidebar = [dict(text=text, public=True, id=key, link="web.books_list", page=key,
                    glyph="glyphicon-" + icon, visibility=0)
               for key, text, icon in (("newest", "書籍", "book"), ("hot", "熱門書籍", "fire"),
                                        ("author", "作者", "user"), ("category", "分類", "tags"))]
    if books is None:
        books = [(f"Book {i}", "Writer") for i in range(min(total, 16))]
    entries = [dict(Books=dict(id=i, title=name, has_cover=True, authors=[dict(id=i, name=author)],
                               data=[], series=[], ratings=[])) for i, (name, author) in enumerate(books, 1)]
    template = {"author": "author.html", "search": "search.html"}.get(section, "index.html")
    return env.get_template(template).render(
        instance="Calibre-Web", title=title, entries=entries, sidebar=sidebar, simple=False,
        query="sea & sky", adv_searchterm="sea & sky", author=None, relevance_order=relevance,
        g=dict(user=user, current_theme=theme, meilisearch_enabled=True, config_authors_max=0,
               constants=dict(EXTENSIONS_AUDIO=[]), shelves_access=[]),
        page=section, id=7, order=order, pagination=Pagination(current, 60, total),
    )


def serve_library(route, html):
    path = urlsplit(route.request.url).path
    if path == "/":
        return route.fulfill(body=html, content_type="text/html")
    if path.startswith("/static/") and (ROOT / path[1:]).is_file():
        return route.fulfill(path=ROOT / path[1:])
    if path.endswith("/ajax/suggest"):
        return route.fulfill(json={"suggestions": [{"href": "/book/1", "cover": "/cover/1", "title": "Sea"}]})
    if path.startswith("/cover/"):
        return route.fulfill(content_type="image/svg+xml", body=(
            '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="426">'
            '<rect width="300" height="426" fill="#465572"/></svg>'))
    if route.request.is_navigation_request():
        return route.fulfill(body="<p>Destination</p>", content_type="text/html")
    return route.fulfill(status=204)


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class LibraryControlsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def library(self, width=1440, height=900, touch=False, **params):
        html = library_page(**params)
        page = self.browser.new_page(viewport=dict(width=width, height=height), has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(3000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])
        page.route("**/*", lambda route: serve_library(route, html))
        page.goto(SITE)
        return page

    def test_theme_zero_keeps_legacy_controls(self):
        page = self.library(theme=0)
        self.assertFalse(page.locator(".library-toolbar").count())
        self.assertTrue(page.locator("#toPageNum").is_visible())
        self.assertTrue(page.locator(".filterheader #new").is_visible())

    def test_sort_menu_names_both_dates_and_keeps_the_category(self):
        page = self.library(section="category", order="pubnew", title="分類：海岸")
        summary = page.locator(".library-sort > summary")
        self.assertIn("最新出版", summary.inner_text())
        summary.click()
        self.assertIn("最新入庫", page.locator("#new").inner_text())
        self.assertEqual(page.locator("#new").get_attribute("href"), "/category/new/7")
        self.assertEqual(page.locator("#pub_new").get_attribute("href"), "/category/pubnew/7")
        self.assertEqual(page.locator("#random").get_attribute("href"), "/category/random/7")
        page.keyboard.press("Escape")
        self.assertFalse(page.locator("#new").is_visible())

    def test_section_specific_sorting(self):
        for section, order, expected in (("hot", "hotdesc", "hotasc"),
                                         ("series", "seriesasc", "seriesdesc")):
            with self.subTest(section=section):
                page = self.library(section=section, order=order)
                page.locator(".library-sort > summary").click()
                self.assertTrue(page.locator(f'.library-sort a[href="/{section}/{expected}/7"]').is_visible())

    def test_search_preserves_terms_and_hides_unsupported_relevance_sorting(self):
        page = self.library(section="search")
        page.locator(".library-sort > summary").click()
        href = page.locator("#pub_new").get_attribute("href")
        self.assertEqual(parse_qs(urlsplit(href).query), {"query": ["sea & sky"]})
        ranked = self.library(section="search", relevance=True)
        self.assertTrue(ranked.locator(".library-relevance").is_visible())
        self.assertFalse(ranked.locator(".library-sort").count())

    def test_grid_list_switch_preserves_deferred_rendering(self):
        page = self.library(width=834, height=1112, touch=True)
        self.assertFalse(page.locator("#books-table").count())
        page.locator("#list-button").tap()
        self.assertTrue(page.locator("#books-table").is_visible())
        self.assertFalse(page.locator("#row-grid").is_visible())
        self.assertEqual(page.locator("#list-button").get_attribute("aria-pressed"), "true")
        page.locator("#grid-button").tap()
        self.assertEqual(page.locator("#grid-button").get_attribute("aria-pressed"), "true")
        self.assertFalse(page.locator("#books-table").is_visible())
        self.assertTrue(page.locator("#row-grid").is_visible())

    def test_grid_reflows_after_rotating_in_list_view(self):
        page = self.library(width=834, height=1112, touch=True)
        page.locator("#list-button").tap()
        page.set_viewport_size(dict(width=1194, height=834))
        # Let the theme finish its debounced layout while the grid is hidden.
        page.wait_for_timeout(550)
        page.locator("#grid-button").tap()
        page.wait_for_function("""() => {
            const books = document.querySelectorAll('#row-grid .book');
            const first = books[0].getBoundingClientRect();
            const second = books[1].getBoundingClientRect();
            const last = books[books.length - 1].getBoundingClientRect();
            const grid = document.getElementById('row-grid').getBoundingClientRect();
            return second.left >= first.right - 1 && last.top > first.bottom && grid.bottom >= last.bottom - 1;
        }""")

    def test_cover_painted_above_library_background(self):
        page = self.library(width=834, height=1112, touch=True)
        cover = page.locator("#row-grid .book img").first
        cover.evaluate("img => img.decode()")
        # An image behind the column background still passes is_visible().
        with Image.open(BytesIO(cover.screenshot())) as image:
            self.assertEqual(image.getpixel((image.width // 2, image.height // 2))[:3], (70, 85, 114))

    def test_tablet_list_title_opens_book_in_same_tab(self):
        for section in ("newest", "author", "search"):
            with self.subTest(section=section):
                page = self.library(width=834, height=1112, touch=True, section=section)
                page.locator("#list-button").tap()
                page.locator("#row-list .title").nth(1).tap()
                page.wait_for_url(SITE + "/book/2")
                self.assertEqual(page.context.pages, [page])

    def test_both_pagers_and_touch_jump_keep_context(self):
        page = self.library(width=834, height=1112, touch=True, section="author", order="pubold")
        pagers = page.locator(".library-pager")
        self.assertEqual(pagers.count(), 2)
        for pager in (pagers.first, pagers.last):
            for rel, n in (("prev", 35), ("next", 37)):
                link = pager.locator(f'a[rel="{rel}"]')
                self.assertEqual(link.get_attribute("href"), f"/author/pubold/7/{n}?query=sea%20sky&ai=1")
        pagers.last.locator(".library-jump:visible").tap()
        field = page.locator('#library-jump-dialog input[type="number"]')
        for n in ("0", "117"):
            field.fill(n)
            field.press("Enter")
            self.assertTrue(field.is_visible())
            self.assertEqual(page.url, SITE + "/")
        field.fill("83")
        field.press("Enter")
        page.wait_for_url("**/author/pubold/7/83?*")
        self.assertEqual(parse_qs(urlsplit(page.url).query), {"query": ["sea sky"], "ai": ["1"]})

    def test_single_page_hides_navigation_but_keeps_sort(self):
        page = self.library(current=1, total=10)
        self.assertFalse(page.locator(".library-pager:visible").count())
        self.assertTrue(page.locator(".library-sort > summary").is_visible())

    def test_endpoints_disable_only_unavailable_page_links(self):
        for number, enabled, disabled in ((1, "next", "prev"), (116, "prev", "next")):
            with self.subTest(number=number):
                page = self.library(current=number)
                pager = page.locator(".library-toolbar .library-pager")
                self.assertTrue(pager.locator(f'a[rel="{enabled}"]').is_visible())
                self.assertFalse(pager.locator(f'a[rel="{disabled}"]').count())
                self.assertEqual(pager.locator('[aria-current="page"]').text_content(), str(number))

    def assert_sort_separated(self, page):
        controls = page.locator(".library-toolbar").locator(
            ".library-title, .library-sort summary, #random, .library-view, .library-pager"
        )
        boxes = controls.evaluate_all("""items => items.map(el => {
            const {left, right, top, bottom} = el.getBoundingClientRect();
            return {name: el.id || el.className || el.tagName, left, right, top, bottom};
        })""")
        self.assertEqual(len(boxes), 5)
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                width = min(a["right"], b["right"]) - max(a["left"], b["left"])
                height = min(a["bottom"], b["bottom"]) - max(a["top"], b["top"])
                self.assertLessEqual(min(width, height), 1, f"Overlap between {a['name']} and {b['name']}")

    def test_long_title_and_controls_fit_desktop_and_touch(self):
        for touch, sizes in ((False, [(1440, 900), (1080, 1600)]),
                             (True, [(834, 1112), (1210, 834), (390, 844), (320, 700)])):
            page = self.library(touch=touch, title="A very long category " * 12)
            for width, height in sizes:
                with self.subTest(width=width):
                    page.set_viewport_size(dict(width=width, height=height))
                    self.assert_sort_separated(page)
                    for selector in ("#library-nav", ".library-toolbar", ".library-sort > summary",
                                     "#list-button", ".library-pager"):
                        item = page.locator(selector).first
                        self.assertTrue(item.is_visible(), selector)
                        box = item.bounding_box()
                        self.assertGreaterEqual(box["x"], -1, selector)
                        self.assertLessEqual(box["x"] + box["width"], width + 1, selector)
                        self.assertTrue(item.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), selector)

    def test_search_submission_and_admin_permissions(self):
        page = self.library(admin=False)
        self.assertFalse(page.locator("#top_admin").count())
        page.locator("#query").fill("sea sky")
        page.locator("#search-suggest .suggest-item").click(trial=True)
        page.keyboard.press("Escape")
        self.assertFalse(page.locator("#search-suggest").is_visible())
        page.locator("#query").press("Enter")
        page.wait_for_url("**/search.simple_search?*")
        self.assertEqual(parse_qs(urlsplit(page.url).query), {"query": ["sea sky"]})

    def test_admin_shortcuts_move_into_account_menu_on_tablet(self):
        page = self.library(width=834, height=1112, touch=True)
        page.locator(".profileDrop").tap()
        for selector in ("#top_admin", "#top_tasks"):
            self.assertTrue(page.locator(".profileDropli " + selector).is_visible())
        page.keyboard.press("Escape")
        page.set_viewport_size(dict(width=1440, height=900))
        for selector in ("#top_admin", "#top_tasks"):
            page.locator("#main-nav > li > " + selector).wait_for(state="visible")

    def test_english_series_sort_fits_with_pager(self):
        page = self.library(locale="en", title="Series", section="series", order="seriesdesc")
        for width in (1440, 1366, 1080, 834, 790, 636, 391, 320):
            with self.subTest(width=width):
                page.set_viewport_size(dict(width=width, height=900))
                self.assert_sort_separated(page)
                self.assertTrue(page.locator(".library-title h2").is_visible())
                for selector in (".library-toolbar", ".library-order", "#random"):
                    item = page.locator(selector)
                    self.assertTrue(item.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), selector)
