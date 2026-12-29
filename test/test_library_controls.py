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
                 admin=True, locale="zh_Hant_TW", title="書籍", books=None, relevance=False,
                 params=None, metadata=False, user_settings=None, account=1, endpoint="web.index", collection_id=7,
                 ai_enabled=True, degraded=False, offset=0, rank=None, search_panel=None, show_random=False,
                 url_calls=None):
    def url_for(endpoint, **values):
        if url_calls is not None:
            url_calls.append((endpoint, values.get("data"), values.get("book_id")))
        if endpoint == "static":
            return "/static/" + values["filename"]
        if endpoint == "web.get_cover":
            return f"/cover/{values['book_id']}"
        if endpoint == "shelf.show_shelf" and "page" in values:
            return f"/shelf/order/7/{values['page']}"
        if endpoint == "shelf.search_to_shelf" and "rank" in values:
            return "/add?" + urlencode(values)
        if endpoint == "web.show_book":
            return f"/book/{values['book_id']}"
        if endpoint == "web.toggle_read":
            return f"/ajax/toggleread/{values['book_id']}"
        if endpoint == "web.books_list":
            path = f"/{values['data']}/{values['sort_param']}"
            if "query" not in values:
                path += f"/{values.get('book_id', 1)}"
            args = {k: v for k, v in values.items() if k not in ("data", "sort_param", "book_id")
                    and v is not None}
            return path + ("?" + urlencode(args, doseq=True) if args else "")
        return "/" + endpoint

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    pager_args = search_panel["values"] if search_panel else (
        {"book_lang": params["book_lang"]} if params and params.get("book_lang") else {})
    env.filters.update(shortentitle=lambda text, length=20: text[:length], last_modified=lambda book: 1,
                       get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str,
                       formatseriesindex=str,
                       url_for_other_page=lambda n: f"/{section}/{order}/{collection_id}/{n}?query=sea%20sky&ai=1" +
                       ("&rank=" + rank if rank else "") +
                       ("&" + urlencode(pager_args, doseq=True) if pager_args else ""))
    labels = {"Home": "首頁", "Back": "返回", "Browse": "瀏覽", "Shelves": "書架",
              "Advanced Search": "進階搜尋", "Account": "帳號",
              "Toggle Navigation": "切換側欄", "Create a Shelf": "建立書架", "About": "關於"}
    translate = (lambda text: labels.get(text, text)) if locale == "zh_Hant_TW" else str
    env.globals.update(url_for=url_for, _=translate, csrf_token=lambda: "", get_flashed_messages=lambda **kw: [])
    user = dict(id=account, view_settings=user_settings or {},
                is_authenticated=True, is_anonymous=False, locale=locale, role_upload=lambda: False,
                role_download=lambda: admin, role_edit_shelfs=lambda: admin, role_viewer=lambda: True,
                role_admin=lambda: admin, show_detail_random=lambda: show_random,
                check_visibility=lambda _: True, name="Reader", shelf=dict(all=lambda: []))
    sidebar = [dict(text=text, public=True, id=key, link="web.books_list", page=key,
                    glyph="glyphicon-" + icon, visibility=0)
               for key, text, icon in (("newest", "書籍", "book"), ("hot", "熱門書籍", "fire"),
                                        ("author", "作者", "user"), ("category", "分類", "tags"))]
    if books is None:
        books = [(f"Book {i}", "Writer") for i in range(min(total, 16))]
    entries = [dict(Books=dict(id=i + offset, title=name, has_cover=True, authors=[dict(id=i, name=author)],
                               data=[], series=[], ratings=[])) for i, (name, author) in enumerate(books, 1)]
    progress = {}
    if metadata:
        for i, row in enumerate(entries, 1):
            row[2] = int(i % 3 == 0)
            row["Books"].update(publishers=[dict(id=32, name="星空社")], tags=[dict(name="海岸")],
                                data=[dict(format="CBZ")], series=[dict(id=8, name="中國翻譯")],
                                ratings=[dict(rating=8)], series_index=i)
            if i % 3 == 1:
                progress[i] = dict(page=12, total=30, percent=40)
    template = {"author": "author.html", "search": "search.html", "advsearch": "search.html",
                "shelf": "shelf.html"}.get(section, "index.html")
    query = (params or {}).get("query", "sea & sky")
    search_context = {}
    if section == "search":
        search_context = dict(searchterm=query, ai_available=ai_enabled, search_degraded=degraded,
                              active_ai=ai_enabled and not degraded and (params or {}).get("ai") == "1")
        if search_panel is not None:
            search_context["search_panel"] = search_panel
    elif section == "advsearch":
        search_context = dict(advanced_values={"book_title": "sea"})
    directory = {"authorlist": "author", "catlist": "category"}.get(section)
    if directory:
        template = "list.html"
        entries = [(dict(id=i, name=f"Name {i}", sort=f"{letter}{i}"), i)
                   for i, letter in enumerate("AABB", 1)]
    return env.get_template(template).render(
        data=directory, charlist=["A", "B"] if directory else [],
        instance="Calibre-Web", title=title, entries=entries, sidebar=sidebar, simple=False,
        query=query, adv_searchterm=query, author=None, relevance_order=relevance, result_count=total, rank=rank,
        request=dict(args=params or {}, endpoint=endpoint), library_progress=progress,
        g=dict(user=user, current_theme=theme, meilisearch_enabled=True, ai_search_enabled=ai_enabled,
               config_authors_max=0,
               constants=dict(EXTENSIONS_AUDIO=[]), shelves_access=[dict(id=1, name="Shelf")] if metadata else []),
        page=section, id=collection_id, shelf=dict(id=7, is_public=True), order=order,
        pagination=None if directory else Pagination(current, 60, total),
        **search_context,
    )


class LibraryRowTest(unittest.TestCase):
    def test_search_grid_and_table_share_links_only_within_one_render(self):
        for author in ("A <B>", "C & D"):
            calls = []
            html = library_page(section="search", current=1, total=1, books=[("Book", author)],
                                metadata=True, relevance=True, url_calls=calls)
            for link in [("web.show_book", None, 1), ("web.books_list", "author", 1),
                         ("web.books_list", "publisher", 32), ("web.books_list", "series", 8)]:
                self.assertEqual(calls.count(link), 1, link)
            grid, table = html.split('<template id="row-list-template">')
            for view in (grid, table):
                self.assertIn("A &lt;B&gt;" if author.startswith("A") else "C &amp; D", view)
                self.assertIn('href="/book/1"', view)
                self.assertIn('href="/publisher/stored/32"', view)
                self.assertIn("data-comic-gallery", view)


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
        if path in ("/search.simple_search", "/search.advanced_search"):
            # Match the results layout's opt-in so Chrome can finish the transition.
            return route.fulfill(content_type="text/html",
                                 body="<!doctype html><style>@view-transition { navigation: auto; }</style>"
                                      "<p>Destination</p>")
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

    def test_author_table_has_complete_titles_metadata_and_deferred_preview(self):
        title = "從海岸延伸到星空的夏日列車" * 4 + " 02"
        page = self.library(section="author", order="abc", metadata=True,
                            user_settings={"personal_home": {"sizes": {"desktop": 129}}},
                            books=[(title, "南川"), ("第二本 第3卷", "南川"), ("第三本", "南川")])
        self.assertTrue(page.locator("#row-list").is_visible())
        self.assertEqual(page.locator("#books-table thead th a").count(), 6)
        self.assertEqual(page.locator("th[aria-sort=ascending] a").get_attribute("href"), "/author/zyx/7")
        self.assertEqual(page.locator("#books-table img, #row-grid img[src]").count(), 0)
        first = page.locator("#books-table tbody tr").first
        self.assertEqual(first.locator(".title").text_content().strip(), title)
        self.assertEqual(first.locator(".library-volume").inner_text(), "02")
        for field in ("星空社", "中國翻譯", "(1)", "40%"):
            self.assertIn(field, first.inner_text())
        self.assertIn("已讀", page.locator("#books-table tbody tr").last.inner_text())
        first.locator(".title").hover()
        page.locator(".library-cover-float").wait_for()
        page.locator("#grid-button").click()
        self.assertTrue(page.locator("#library-density").is_hidden())
        size = page.locator(".ph-count").inner_text()
        page.reload()
        self.assertTrue(page.locator("#row-grid").is_visible())
        self.assertEqual(page.locator(".ph-count").inner_text(), size)
        self.assertEqual(page.locator("#row-grid").get_attribute("data-cover-size"), "tiny")
        self.assertEqual(page.locator(".library-credits").first.locator("dt").all_text_contents(),
                         ["作者", "社團", "類型"])
        page.locator("#list-button").click()
        self.assertEqual(page.locator("#library-density").input_value(), "standard")

    def test_quick_filter_replaces_paged_results_and_retains_selection(self):
        page = self.library(section="author", order="abc", metadata=True)

        def query(route):
            url = urlsplit(route.request.url)
            self.assertEqual(url.path, "/author/abc/7")
            args = {k: v[0] for k, v in parse_qs(url.query).items()}
            total = 0 if args.get("quick") == "空" else 1 if args else 300
            route.fulfill(content_type="text/html", body=library_page(
                section="author", order="abc", metadata=True, current=1, total=total, params=args))

        page.route("**/author/**", query)
        page.fill("[name=quick]", "南川 02")
        page.select_option("[name=read_state]", "reading")
        page.select_option("[name=stars]", "4")
        page.wait_for_url("**/*stars=4")
        expected = {"quick": ["南川 02"], "read_state": ["reading"], "stars": ["4"]}
        for selector in ("#desc", "th[aria-sort] a"):
            link = page.locator(selector).get_attribute("href")
            self.assertEqual(parse_qs(urlsplit(link).query), expected)
        self.assertEqual(page.locator("#books-table tbody tr").count(), 1)
        self.assertEqual(page.locator(".library-pager").count(), 0)
        page.fill("[name=quick]", "空")
        page.locator("#library-feedback span").first.wait_for()
        page.locator("#library-filter button[type=reset]").click()
        page.locator(".library-pager").first.wait_for()
        self.assertEqual(page.url, SITE + "/author/abc/7")
        self.assertEqual(page.locator(".library-pager").count(), 2)
        self.assertFalse(page.locator("#library-feedback span").last.is_visible())

    def test_author_table_uses_full_width_without_goodreads_portrait(self):
        page = self.library(section="author", order="abc", metadata=True, width=834, touch=True)
        for width in (834, 768, 1440):
            page.set_viewport_size(dict(width=width, height=980))
            table = page.locator("#row-list")
            self.assertTrue(table.evaluate("el => el.scrollWidth === el.clientWidth"), width)
            self.assertGreater(table.bounding_box()["width"], (width - (240 if width >= 1024 else 0)) * .9)

    def test_relevance_filters_tags_across_views_without_bulk_shelf_actions(self):
        page = self.library(section="search", relevance=True, metadata=True, width=834, touch=True)
        page.fill("[name=quick]", "作者")
        self.assertEqual(page.locator("#row-grid .book:visible").count(), 0)
        page.fill("[name=quick]", "海岸 星空社")
        page.select_option("[name=read_state]", "reading")
        self.assertEqual(page.locator("#row-grid .book:visible").count(), 6)
        self.assertTrue(page.locator("#shelf-actions").is_hidden())
        page.locator("#list-button").tap()
        self.assertEqual(page.locator("#books-table tbody tr:visible").count(), 6)
        link = page.locator("#books-table .title").first
        link.dispatch_event("pointerdown", dict(pointerType="touch", isPrimary=True, clientX=10, clientY=10))
        link.dispatch_event("pointermove", dict(pointerType="touch", isPrimary=True, clientX=13, clientY=14))
        page.locator("#library-preview[open]").wait_for()
        self.assertIn("12 / 30", page.locator(".library-preview-position").inner_text())
        page.locator("#library-preview > button").tap()
        page.locator("#library-filter button[type=reset]").tap()
        self.assertFalse(page.locator("#shelf-actions").evaluate("s => s.hidden"))
        self.assertEqual(page.locator("#books-table tbody tr:visible").count(), 16)

    def test_filtered_search_url_does_not_offer_bulk_add(self):
        page = self.library(section="search", relevance=True, metadata=True,
                            params={"quick": "Writer 海岸", "read_state": "reading"})
        self.assertEqual(page.locator("#row-grid .book:visible").count(), 6)
        self.assertEqual(page.locator("#shelf-actions").count(), 0)

    def test_preview_updates_selected_book_once_and_reports_failure(self):
        page = self.library(metadata=True)
        page.route("**/ajax/toggleread/*", lambda route: route.fulfill(status=400))
        page.locator(".library-jacket").first.hover()
        page.locator(".library-peek").first.click()
        change = page.locator("#library-preview form button")
        with page.expect_request("**/ajax/toggleread/1") as sent:
            change.click()
        self.assertEqual(sent.value.method, "POST")
        self.assertIn("read_status", sent.value.post_data)
        self.assertIn("csrf_token", sent.value.post_data)
        page.locator("#library-preview [role=alert]").wait_for()
        self.assertTrue(change.is_disabled())
        page.locator("#library-preview > button").click()
        page.locator(".library-jacket").nth(2).hover()
        page.locator(".library-peek").nth(2).click()
        self.assertTrue(change.is_enabled())
        self.assertEqual(change.inner_text(), "取消已讀")
        with page.expect_request("**/ajax/toggleread/3") as sent:
            change.click()
        self.assertNotIn("read_status", sent.value.post_data)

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

    def test_page_links_restore_view_and_density_before_deferred_scripts(self):
        # Hold the interaction script until the next page has actually painted.
        # A check after the load event alone cannot detect the transient grid.
        for section, view, density in (("newest", "list", "tight"), ("author", "grid", "tiny"),
                                       ("author", "list", "standard"), ("search", "list", "tight")):
            with self.subTest(section=section, view=view):
                settings = {"personal_home": {"sizes": {"desktop": 125}}}
                page = self.library(section=section, user_settings=settings)
                page.locator(f"#{view}-button").click()
                if view == "list":
                    page.select_option("#library-density", density)
                target = library_page(section=section, current=37, user_settings=settings)
                page.route(f"**/{section}/new/7/37?*", lambda route: route.fulfill(
                    body=target, content_type="text/html"))
                pending = []
                page.route("**/static/js/library.js", lambda route: pending.append(route))
                page.add_init_script("""window.paints = [];
                    requestAnimationFrame(function record() {
                        const grid = document.querySelector('#row-grid');
                        const table = document.querySelector('#books-table');
                        const active = grid?.offsetWidth ? grid : table?.offsetWidth ? table.closest('#row-list') : null;
                        if (active) window.paints.push([active.id, active.dataset.coverSize || active.dataset.density,
                            document.querySelector('.library-view [aria-pressed=true]')?.id]);
                        requestAnimationFrame(record);
                    });""")
                with page.expect_navigation(wait_until="commit"):
                    page.locator('.library-toolbar a[rel=next]').evaluate("link => link.click()")
                page.wait_for_function("window.paints.length >= 3")
                self.assertEqual(len(pending), 1)
                pending[0].fulfill(path=ROOT / "static/js/library.js")
                page.wait_for_load_state()
                frames = page.evaluate("window.paints")
                self.assertEqual(frames, [[f"row-{view}", density, f"{view}-button"]] * len(frames))
                self.assertTrue(page.locator(f"#row-{view}").is_visible())
                if view == "list":
                    self.assertFalse(page.locator("#row-grid img[src]").count())
                else:
                    self.assertFalse(page.locator("#books-table").count())

    def test_book_links_remain_available_without_scripting(self):
        page = self.browser.new_page(java_script_enabled=False)
        self.addCleanup(page.close)
        html = library_page(section="author")
        page.route("**/*", lambda route: serve_library(route, html))
        page.goto(SITE)
        self.assertTrue(page.locator("#row-grid .library-title-link").first.is_visible())
        self.assertTrue(page.locator("#list-button").is_hidden())
        self.assertTrue(page.locator("#library-density").is_hidden())

    def test_ranked_url_does_not_flash_unfiltered_results(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(3000)
        html = library_page(section="search", relevance=True, metadata=True, params={"read_state": "reading"})
        page.route("**/*", lambda route: serve_library(route, html))
        pending = []
        page.route("**/static/js/library.js", lambda route: pending.append(route))
        page.goto(SITE, wait_until="commit")
        page.locator("#row-list").wait_for(state="attached")
        self.assertTrue(page.locator("#row-grid").is_hidden())
        pending[0].fulfill(path=ROOT / "static/js/library.js")
        page.wait_for_load_state()
        self.assertEqual(page.locator("#row-grid .book:visible").count(), 6)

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
                # The real gallery uses the shared layout's cross-document opt-in.
                # A bare destination cancels Chrome's pending transition.
                page.route("**/book/2", lambda route: route.fulfill(
                    content_type="text/html",
                    body="<!doctype html><style>@view-transition { navigation: auto; }</style><p>Gallery</p>"))
                page.locator("#list-button").tap()
                page.locator("#row-list .title").nth(1).tap()
                page.wait_for_url(SITE + "/book/2")
                self.assertEqual(page.locator("p").inner_text(), "Gallery")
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
                    clear = page.locator("#library-filter button[type=reset]").bounding_box()
                    count = page.locator(".ph-count").bounding_box()
                    self.assertTrue(clear["x"] + clear["width"] <= count["x"] or
                                    clear["y"] + clear["height"] <= count["y"], width)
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
        self.assertFalse(page.locator("#ai_lucky_btn, .search-modes").count())
        with page.expect_request("**/ajax/suggest?*") as suggest:
            page.locator("#query").fill("sea sky")
        self.assertEqual(parse_qs(urlsplit(suggest.value.url).query)["q"], ["sea sky"])
        page.locator("#search-suggest .suggest-item").click(trial=True)
        self.assertEqual(page.locator("#search-suggest .sh-footer button").count(), 1)
        page.keyboard.press("Escape")
        self.assertFalse(page.locator("#search-suggest").is_visible())
        with page.expect_request("**/search.simple_search") as submission:
            page.locator("#query").press("Enter")
        self.assertEqual(submission.value.method, "POST")
        fields = parse_qs(submission.value.post_data, keep_blank_values=True)
        self.assertEqual(fields["query"], ["sea sky"])
        self.assertIn("csrf_token", fields)
        self.assertEqual(fields["ai"], ["1"])

    def test_new_search_defaults_to_hybrid_even_from_keyword_results(self):
        for button in ("#query_submit", "#search-suggest .sh-footer button"):
            with self.subTest(button=button):
                page = self.library(width=834, touch=True, section="search", params={"ai": "0"})
                page.locator("#query").fill("new 海")
                page.locator(".suggest-item").wait_for()
                with page.expect_request("**/search.simple_search") as submission:
                    page.locator(button).tap()
                fields = parse_qs(submission.value.post_data, keep_blank_values=True)
                self.assertEqual(fields["query"], ["new 海"])
                self.assertEqual(fields["ai"], ["1"])
                self.assertIn("csrf_token", fields)

    def test_result_mode_switch_reuses_original_query_even_without_matches(self):
        query = '海 & "sky" + moon'
        for mode, other, total, touch in (("1", "0", 15, False), ("0", "1", 0, True)):
            with self.subTest(mode=mode):
                page = self.library(section="search", params={"ai": mode, "query": query},
                                    current=1, total=total, relevance=True,
                                    width=834 if touch else 1440, touch=touch)
                buttons = page.locator(".search-modes button[name=ai]")
                self.assertEqual(buttons.count(), 2)
                selected = page.locator('.search-modes button[aria-pressed="true"]')
                self.assertEqual(selected.get_attribute("value"), mode)
                target = page.locator(f'.search-modes button[value="{other}"]')
                with page.expect_request("**/search.simple_search") as submission:
                    if touch:
                        target.tap()
                    else:
                        target.click()
                self.assertEqual(submission.value.method, "POST")
                fields = parse_qs(submission.value.post_data, keep_blank_values=True)
                self.assertEqual(fields["query"], [query])
                self.assertEqual(fields["ai"], [other])
                self.assertIn("csrf_token", fields)

    def test_fallback_allows_explicit_keyword_search_even_with_ai_in_url(self):
        page = self.library(section="search", params={"ai": "1"}, degraded=True, width=834, touch=True)
        self.assertEqual(page.locator(".search-modes button:enabled").count(), 2)
        with page.expect_request("**/search.simple_search") as submission:
            page.locator('.search-modes button[value="0"]').tap()
        self.assertEqual(parse_qs(submission.value.post_data), {"query": ["sea & sky"], "ai": ["0"]})

    def test_no_switch_on_advanced_or_keyword_only_installation(self):
        self.assertFalse(self.library(section="advsearch").locator(".search-modes").count())
        page = self.library(section="search", ai_enabled=False)
        self.assertFalse(page.locator(".search-modes").count())
        page.locator("#query").fill("sea")
        with page.expect_request("**/search.simple_search") as submission:
            page.locator("#query").press("Enter")
        self.assertEqual(parse_qs(submission.value.post_data).get("ai", ["0"]), ["0"])

    def test_keyword_history_overrides_hybrid_default(self):
        page = self.library()
        items = [dict(id=7, query="sea", mode="keyword", count=3)]
        page.route("**/search.recent_searches", lambda r: r.fulfill(
            json=dict(items=items, enabled=True, previews=False)))
        page.locator("#query").focus()
        with page.expect_request("**/search.simple_search") as submission:
            page.locator(".sh-replay").click()
        self.assertEqual(submission.value.method, "POST")
        fields = parse_qs(submission.value.post_data)
        self.assertEqual(fields["query"], ["sea"])
        self.assertEqual(fields["ai"], ["0"])

    def test_history_preview_and_replay_do_not_use_live_suggestions(self):
        for touch, width in ((False, 1440), (True, 834)):
            page = self.library(width=width, height=1000, touch=touch)
            requests = []
            page.on("request", lambda req: requests.append(urlsplit(req.url).path))
            items = [dict(id=i, query=f"Moon <{i}>", mode="ai", count=42) for i in range(1, 11)]
            books = [dict(cover=f"/cover/{i}", title=f"Book {i}", href=f"/book/{i}") for i in range(3)]
            page.route("**/search.recent_searches", lambda r: r.fulfill(
                json=dict(items=items, enabled=True, previews=True)))
            page.route("**/search.recent_searches/*/preview", lambda r: r.fulfill(json=dict(books=books)))
            page.locator("#query").focus()
            first = page.locator(".sh-replay").first
            first.wait_for()
            self.assertEqual(page.locator(".sh-replay").count(), 8)
            self.assertIn("Moon <1>", first.inner_text())
            self.assertFalse(first.locator(".sh-mode:visible").count())
            if touch:
                page.locator(".sh-toggle").first.tap()
            else:
                first.hover()
            page.locator(".sh-book").first.wait_for()
            self.assertEqual(page.locator(".sh-book").count(), 3)
            self.assertEqual(page.locator(".sh-floating").count(), int(not touch))
            self.assertNotIn("/ajax/suggest", requests)
            with page.expect_request("**/search.simple_search") as submission:
                page.locator(".sh-more").click()
            fields = parse_qs(submission.value.post_data)
            self.assertEqual(fields["query"], ["Moon <1>"])
            self.assertEqual(fields["ai"], ["1"])

    def test_advanced_history_replays_id_from_row_and_preview(self):
        for touch, width in ((False, 1440), (True, 834)):
            page = self.library(width=width, height=1000, touch=touch)
            items = [dict(id=i, query="標籤 Blue · " + "風景、" * 25 + "排除書架 <Draft>", mode=mode, count=2)
                     for i, mode in enumerate(("advanced", "keyword", "ai"), 1)]
            page.route("**/search.recent_searches", lambda r: r.fulfill(
                json=dict(items=items, enabled=True, previews=True)))
            page.route("**/search.recent_searches/1/preview", lambda r: r.fulfill(json=dict(books=[])))
            page.locator("#query").focus()
            first = page.locator(".sh-replay").first
            first.wait_for()
            self.assertEqual(page.locator(".sh-mode:visible").all_text_contents(), ["進階", "關鍵字"])
            if touch:
                page.locator(".sh-toggle").first.tap()
                self.assertEqual(page.locator(".sh-criteria").text_content(), items[0]["query"])
            with page.expect_request("**/search.advanced_search") as submission:
                if touch:
                    page.locator(".sh-more").tap()
                else:
                    first.click()
            self.assertEqual(submission.value.method, "POST")
            fields = parse_qs(submission.value.post_data, keep_blank_values=True)
            self.assertEqual(fields, {"history_id": ["1"], "csrf_token": [""]})

    def test_dismiss_cancels_pending_suggestions_and_input_resets_selection(self):
        page = self.library()
        field = page.locator("#query")
        field.fill("sea")
        field.press("Escape")
        page.wait_for_timeout(300)
        self.assertFalse(page.locator("#search-suggest").is_visible())
        field.fill("river")
        page.locator(".suggest-item").wait_for()
        field.press("ArrowDown")
        field.fill("island")
        with page.expect_request("**/search.simple_search") as submission:
            field.press("Enter")
        self.assertEqual(parse_qs(submission.value.post_data)["query"], ["island"])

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
