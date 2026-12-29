"""Touch and keyboard coverage for the caliBlur gallery with no user data."""
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1] / "cps"


def book_page(formats, editor=True, download=True, thumbnails=False, title="Book " * 30, pages=32, hub=None,
              languages=(), series=(), custom=(), creator_rows=(), discovery=False, full_page=False,
              description="", upload=False):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    if creator_rows:
        from cps.creator_directory import monogram
        env.globals.update(creator_gallery=lambda entry: creator_rows, creator_monogram=monogram)
    if hub:
        env.globals.update(gallery_summary=hub, page_favorites_url="/favorites", discovery_enabled=discovery,
                           gallery_tags=dict(tags=[dict(id="4", group="Season", label="Summer")]))
    env.filters.update(yesno=lambda value, yes, no: yes if value or (not full_page and no == "layout.html") else no, get_series_srcset=str,
                       get_cover_srcset=str, cache_timestamp=str, last_modified=lambda book: 1,
                       content_page_count=lambda book: pages, formatfloat=lambda value, digits: str(value),
                       escapedlink=lambda url, text: f'<a href="{url}">{text}</a>')

    def url_for(endpoint, **values):
        if endpoint == "static":
            return "/static/" + values["filename"]
        if endpoint in ("web.page_thumb", "web.page_original"):
            return f"/{endpoint}/{values['book_id']}/{values['page']}"
        if hub and endpoint == "web.read_book":
            return "/read/7/cbz" + ("?p=1" if values.get("p") else "")
        if hub and endpoint == "web.books_list" and "book_id" in values:
            return f"/web.books_list/{values['book_id']}"
        if hub and endpoint == "web.creator_directory":
            return "/creators?who=" + values["who"]
        if endpoint == "web.discovery":
            return f"/web.discovery/{values['book_id']}?account={values['account']}"
        if endpoint == "web.similar_books":
            return f"/book/{values['book_id']}/similar?account={values['account']}"
        if "book_format" in values:
            return "/" + endpoint + "/" + values["book_format"]
        return "/" + endpoint

    user = dict(id=1, role_download=lambda: download, role_viewer=lambda: True, role_edit=lambda: editor,
                is_anonymous=False, is_authenticated=True, locale="zh_Hant_TW",
                check_visibility=lambda mask: editor, shelf=dict(all=lambda: [1]))
    if full_page:
        env.filters.update(shortentitle=lambda text, length: text, url_for_other_page=str)
        env.globals.update(page="book", get_flashed_messages=lambda **kw: [])
        user.update(role_upload=lambda: upload, role_admin=lambda: False)
    page = env.get_template("detail.html").render(
        is_xhr=not (hub or full_page), url_for=url_for, _=lambda message, **kw: Markup(message) % kw if kw else message, csrf_token=lambda: "",
        config={"config_content_thumbs_enabled": thumbnails},
        g=dict(user=user, current_theme=1, allow_upload=upload, shelves_access=[dict(id=1, name="Bookshelf")]),
        cc=[dict(id=i, name=name, datatype="bool") for i, (name, _) in enumerate(custom)],
        entry=dict({f"custom_column_{i}": [] if value is None else [dict(value=value)]
                    for i, (_, value) in enumerate(custom)}, id=7, title=title, ratings=[], languages=languages, series=series, series_index=3,
                   reader_list=[f for f in formats if f.lower() not in ("zip", "rar", "tar")],
                   ordered_authors=[dict(id=2, name="Writer")], publishers=[dict(id=3, name="Publisher")],
                   tags=[dict(id=4, name="Summer")], comments=[dict(text=description)] if description else [],
                   data=[dict(format=f, uncompressed_size=3000) for f in formats], pubdate="0101-01-01"),
    )
    if full_page:
        return page
    pane = "col-sm-10 comic-pane" if 'class="book-meta gh-active"' in page else "col-sm-10"
    body, scripts = page.split('<script type="text/template"', 1)
    # The page layout inserts the body directly in col-sm-10, unlike the modal.
    body = body.split('<div class="container-fluid">', 1)[1].rsplit("</div>", 1)[0]
    return """<!doctype html><html lang="zh_Hant_TW">
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width">
        <link rel="stylesheet" href="/static/css/libs/bootstrap.min.css">
        <link rel="stylesheet" href="/static/css/style.css">
        <link rel="stylesheet" href="/static/css/caliBlur.css">
        <link rel="stylesheet" href="/static/css/caliBlur_override.css">
        <body class="book blur">
        <div class="navbar navbar-default navbar-static-top"><div class="container-fluid">
        <div class="navbar-header"><button class="navbar-toggle" data-toggle="collapse" data-target=".navbar-collapse">
        <span class="sr-only">Toggle Navigation</span></button><a class="navbar-brand" href="/">Calibre-Web</a></div>
        <form class="navbar-form navbar-left" role="search"><input type="search" id="query"></form>
        <div class="navbar-collapse collapse"><ul class="nav navbar-nav navbar-right" id="main-nav"></ul></div>
        </div></div>
        <div id="loader" hidden></div><div class="container-fluid"><div class="row-fluid">
        <div class="col-sm-2"><nav class="navigation"><ul class="list-unstyled" id="scnd-nav">
        <li class="nav-head hidden-xs">Browse</li><li id="nav_new"><a href="/books">Books</a></li>
        </ul></nav></div>
        <div class="%s">""" % pane + body + """</div></div></div>
        <script src="/static/js/libs/jquery.min.js"></script>
        <script src="/static/js/libs/jquery.form.min.js"></script>
        <script src="/static/js/libs/underscore-umd-min.js"></script>
        <script src="/static/js/libs/bootstrap.min.js"></script>
        <script src="/static/js/libs/jquery.visible.min.js"></script>
        <script src="/static/js/libs/readmore.min.js"></script>
        <script src="/static/js/caliBlur.js"></script>
        <script type="text/template" """ + scripts


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class GalleryToolbarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def gallery(self, formats=("cbz",), touch=True, **roles):
        html = book_page(formats, **roles)
        page = self.browser.new_page(viewport=dict(width=834, height=1210), has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(2500)
        self.errors = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                return route.fulfill(body=html, content_type="text/html")
            if path.startswith("/static/"):
                return route.fulfill(path=ROOT / path.lstrip("/"))
            if path == "/web.get_cover" or path.startswith("/web.page_thumb/"):
                return route.fulfill(content_type="image/svg+xml", body=(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="460">'
                    '<rect width="320" height="460" fill="#456"/></svg>'))
            return route.fulfill(status=204)

        page.route("**/*", serve)
        page.goto("http://gallery.test/")
        self.assertEqual(self.errors, [])
        return page

    def test_epub_cover_recovers_from_two_busy_responses_without_gallery(self):
        page = self.gallery(("epub",), full_page=True)
        requests = []

        def cover(route):
            requests.append(route.request.url)
            if len(requests) <= 2:
                return route.fulfill(status=503, headers={"Cache-Control": "private, no-store"})
            route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="320" height="460"/>')

        page.route("**/cover/7/lg*", cover)
        page.locator("#detailcover").evaluate("img => img.src = '/cover/7/lg?c=abc'")
        page.wait_for_function("document.querySelector('#detailcover').naturalWidth === 320", timeout=6000)
        self.assertEqual(requests, ["http://gallery.test/cover/7/lg?c=abc"] * 3)
        self.assertEqual(self.errors, [])

    def test_hub_actions_match_permissions_and_keep_format_menus(self):
        state = dict(status="new", page=0, total=32, when=None)
        page = self.gallery(("cbz", "epub"), thumbnails=True, hub=state, title="Summer", editor=False)
        self.assertEqual(page.locator("#edit_book, #archived_form, .gh-series").count(), 0)
        self.assertEqual(page.locator(".gh-badge").all_inner_texts(), ["CBZ"])
        page.set_viewport_size(dict(width=320, height=640))
        self.assertEqual(page.locator(".gh-buttons > .btn-group a").evaluate_all(
            "items => items.map(a => a.getAttribute('href'))"), ["/web.download_link/cbz", "/web.download_link/epub"])
        for menu in ("#btnGroupDrop1", "#read-in-browser"):
            if menu == "#read-in-browser":
                page.tap(".gh-menu")
            page.tap(menu)
            self.assertEqual(page.locator(".open .dropdown-menu a:visible").count(), 2)
            self.assertTrue(page.locator(".open .dropdown-menu").evaluate(
                "e => e.getBoundingClientRect().left >= 0 && e.getBoundingClientRect().right <= innerWidth"))
            page.keyboard.press("Escape")
        restricted = self.gallery(thumbnails=True, hub=state, editor=False, download=False)
        self.assertEqual(restricted.locator(".gallery-download, #edit_book, #archived_form").count(), 0)
        self.assertTrue(restricted.is_visible(".gh-primary"))
        self.assertEqual(self.errors, [])

    def test_only_comics_use_the_gallery_and_its_preferred_format(self):
        page = self.gallery(formats=("epub",), thumbnails=True, title="Novel")
        self.assertFalse(page.locator(".comic-gallery, #thumbs-grid").count())
        self.assertTrue(page.locator("#title").is_visible())
        self.assertEqual(page.get_by_text("Novel", exact=True).count(), 1)
        self.assertEqual(page.locator("#readbtn").get_attribute("target"), "_blank")
        mixed = self.gallery(formats=("epub", "cbt", "cbz"), thumbnails=True)
        self.assertEqual(mixed.locator("#thumbs-grid a").first.get_attribute("href"),
                         "/web.read_book/cbz?p=1")

    def test_preview_archives_keep_the_existing_readable_format(self):
        for archive in ("ZIP", "RAR", "TAR"):
            with self.subTest(archive=archive):
                page = self.gallery(formats=(archive, "epub"), thumbnails=True)
                first = page.locator("#thumbs-grid a").first
                self.assertEqual(page.locator("#thumbs-grid a").count(), 28)
                self.assertEqual(first.get_attribute("href"), "/web.read_book/epub?p=1")
                self.assertEqual(first.locator("img").get_attribute("src").split("?")[0],
                                 "/web.page_thumb/7/1")

    def test_batch_change_reveals_first_thumbnail_below_sticky_toolbar(self):
        page = self.gallery(thumbnails=True, touch=False, pages=60, title="Archive")
        page.set_viewport_size(dict(width=1024, height=768))
        for button, number in (("#thumbs-next", "29"), ("#thumbs-prev", "1")):
            page.locator(button).click()
            page.locator(f"#thumbs-grid a[data-page='{number}']").wait_for()
            first = page.locator("#thumbs-grid a").first
            self.assertEqual(first.get_attribute("data-page"), number)
            toolbar = page.locator("#gallery-toolbar").bounding_box()
            self.assertGreaterEqual(first.bounding_box()["y"], toolbar["y"] + toolbar["height"])
            self.assertLess(first.bounding_box()["y"], 768)

    def test_large_cover_and_thumb_grid_share_desktop_baseline(self):
        page = self.gallery(thumbnails=True, touch=False, title="Summer issue")
        page.set_viewport_size(dict(width=1440, height=920))
        self.assertTrue(page.locator(".single.comic-gallery").is_visible())
        self.assertEqual(page.get_by_text("Summer issue", exact=True).count(), 1)
        self.assertTrue(page.locator("#gallery-toolbar #title").is_visible())
        columns = []
        for collapsed in (False, True):
            if collapsed:
                page.locator("#gallery-navigation-toggle").click()
            cover = page.locator("#detailcover").bounding_box()
            first = page.locator("#thumbs-grid a").first.bounding_box()
            self.assertAlmostEqual(cover["y"], first["y"], delta=2)
            self.assertGreater(first["x"], cover["x"] + cover["width"])
            self.assertGreater(cover["width"], first["width"] * 2)
            self.assertGreaterEqual(page.get_by_text("Writer", exact=True).bounding_box()["y"],
                                    cover["y"] + cover["height"])
            columns.append(page.locator("#thumbs-grid a").evaluate_all(
                "links => links.map(a => a.getBoundingClientRect().y).filter((y, i, rows) => y === rows[0]).length"))
        self.assertGreater(columns[1], columns[0])
        self.assertEqual(self.errors, [])

    def test_portrait_metadata_sits_beside_cover_and_grid_spans_below(self):
        page = self.gallery(thumbnails=True, title="Summer issue", pages=28)
        page.set_viewport_size(dict(width=834, height=1112))
        cover = page.locator("#detailcover").bounding_box()
        grid = page.locator("#thumbs-grid").bounding_box()
        for selector in ("#title", "#readbtn", "#btnGroupDrop1cbz"):
            box = page.locator(selector).bounding_box()
            self.assertGreaterEqual(box["x"], cover["x"] + cover["width"], selector)
            self.assertLessEqual(box["y"] + box["height"], grid["y"], selector)
        self.assertGreater(grid["y"], cover["y"] + cover["height"])
        self.assertGreater(grid["width"], 750)
        self.assertLessEqual(grid["y"] + grid["height"], 1112)
        links = page.locator("#thumbs-grid a")
        self.assertEqual(links.count(), 28)
        self.assertIn("28", page.locator(".gallery-page-count").inner_text())
        self.assertFalse(page.locator("#thumbs-nav").is_visible())
        rows = links.evaluate_all("links => links.map(a => Math.round(a.getBoundingClientRect().y))")
        self.assertEqual([rows.count(y) for y in sorted(set(rows))], [7, 7, 7, 7])
        page.set_viewport_size(dict(width=1210, height=834))
        page.locator(".row-fluid > .col-sm-2 #scnd-nav").wait_for()
        self.assertAlmostEqual(page.locator("#detailcover").bounding_box()["y"],
                               links.first.bounding_box()["y"], delta=2)
        self.assertEqual(page.get_by_text("Summer issue", exact=True).count(), 1)
        self.assertEqual(self.errors, [])

    def test_gallery_facts_align_and_keep_the_original_links(self):
        page = self.gallery(thumbnails=True, pages=28)
        facts = page.locator(".gallery-facts")
        self.assertEqual(facts.locator("dt").all_inner_texts(), ["作者", "出版社", "頁數"])
        self.assertEqual(facts.locator("dd").all_inner_texts(), ["Writer", "Publisher", "28 頁"])
        self.assertEqual(facts.locator("dd a").count(), 2)
        for width in (390, 834, 1440):
            page.set_viewport_size(dict(width=width, height=1000))
            left = facts.locator("dd").evaluate_all("items => items.map(e => e.getBoundingClientRect().left)")
            self.assertEqual(len(set(left)), 1)

    def test_gallery_custom_count_is_a_fallback_until_the_archive_count_arrives(self):
        page = self.gallery(thumbnails=True)
        html = book_page(("cbz",), thumbnails=True, pages=0).replace(
            '<dl class="gallery-facts"', '<div class="real_custom_columns">PAGES: 1,024 頁</div><dl class="gallery-facts"')
        pending = []
        page.route("http://gallery.test/", lambda route: route.fulfill(body=html, content_type="text/html"))
        page.route("**/web.page_count", lambda route: pending.append(route))
        page.reload(wait_until="domcontentloaded")
        count = page.locator(".comic-gallery .gallery-page-count dd")
        self.assertEqual(count.inner_text(), "1,024 頁")
        self.assertFalse(page.locator(".real_custom_columns").count())
        pending[0].fulfill(json={"count": 31})
        page.locator("#thumbs-grid a").first.wait_for()
        self.assertEqual(count.inner_text(), "31 頁")
        self.assertEqual(self.errors, [])

    def test_page_numbers_match_reader_links_across_thumbnail_batches(self):
        page = self.gallery(thumbnails=True)
        links = page.locator("#thumbs-grid a")
        self.assertTrue(page.locator("#thumbs-nav").is_visible())
        page.evaluate("sessionStorage.setItem('comic-page:7', '31')")
        for button, numbers in ((None, range(1, 29)), ("#thumbs-next", range(29, 33)),
                                ("#thumbs-prev", range(1, 29))):
            if button:
                page.locator(button).tap()
                page.locator(f"#thumbs-grid a[data-page='{numbers.start}']").wait_for()
            self.assertEqual(links.locator(".thumb-page-number").all_text_contents(), list(map(str, numbers)))
            self.assertEqual(links.evaluate_all("links => links.map(a => a.search)"),
                             [f"?p={n}" for n in numbers])
            self.assertEqual(links.locator("img").evaluate_all("images => images.map(i => new URL(i.src).pathname)"),
                             [f"/web.page_thumb/7/{n}" for n in numbers])
            current = page.locator("#thumbs-grid a[aria-current='page']")
            self.assertEqual(current.evaluate_all("links => links.map(a => a.dataset.page)"),
                             ["31"] if 31 in numbers else [])
        self.assertEqual(self.errors, [])

    def test_long_title_and_reader_actions_fit_narrow_gallery(self):
        title = "夏日特刊" * 25
        page = self.gallery(thumbnails=True, title=title, editor=False, download=False)
        for width in (834, 390, 320):
            page.set_viewport_size(dict(width=width, height=1024))
            self.assertEqual(page.get_by_text(title, exact=True).count(), 1)
            self.assertTrue(page.locator("#title").is_visible())
            self.assertFalse(page.locator("#gallery-more, #edit_book, [id^=btnGroupDrop]").count())
            for selector in ("#title", "#readbtn", "#thumbs-grid"):
                box = page.locator(selector).bounding_box()
                self.assertGreaterEqual(box["x"], 0, selector)
                self.assertLessEqual(box["x"] + box["width"], width, selector)
        self.assertEqual(self.errors, [])

    def test_portrait_scroll_is_restored_after_late_toolbar_layout(self):
        page = self.gallery(thumbnails=True, title="Summer issue")
        # Keep the denser portrait grid tall enough to exercise scroll restoration.
        page.set_viewport_size(dict(width=834, height=850))
        page.route("**/web.read_book/*", lambda route: route.fulfill(body="Reader", content_type="text/html"))
        page.evaluate("document.querySelector('.col-sm-10').scrollTop = 320")
        page.locator('#thumbs-grid a[data-page="11"]').tap()
        page.wait_for_url("**/web.read_book/cbz?p=11")
        # Make sure the first paint happens before portrait layout is applied.
        pending = []
        page.route("**/js/caliBlur.js", lambda route: pending.append(route))
        page.go_back(wait_until="commit")
        page.wait_for_function("document.querySelector('#thumbs-grid a') !== null")
        page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        self.assertEqual(page.evaluate("history.state.comicGallery.pane"), 320)
        pending[0].fulfill(path=ROOT / "static/js/caliBlur.js")
        page.wait_for_function("document.body.classList.contains('gallery-portrait')")
        page.wait_for_function("document.querySelector('.col-sm-10').scrollTop === 320")
        self.assertFalse(self.errors)

    def test_portrait_drawer_and_rotation(self):
        page = self.gallery()
        toggle = page.locator("#gallery-navigation-toggle")
        nav = page.locator("#scnd-nav")
        drawer = page.locator("#gallery-navigation")
        self.assertFalse(nav.is_visible())
        self.assertEqual(page.locator("#gallery-toolbar").bounding_box()["width"], 834)
        self.assertEqual(page.locator(".single").bounding_box()["width"], 834)
        self.assertGreater(page.locator("#detailcover").bounding_box()["width"], 140)
        toggle.focus()
        page.keyboard.press("Enter")
        self.assertTrue(nav.is_visible())
        self.assertTrue(page.evaluate("document.activeElement.closest('dialog') !== null"))
        page.keyboard.press("Escape")
        drawer.wait_for(state="hidden")
        self.assertEqual(page.evaluate("document.activeElement.id"), "gallery-navigation-toggle")
        toggle.tap()
        drawer.locator("button").tap()
        drawer.wait_for(state="hidden")
        toggle.tap()
        page.touchscreen.tap(760, 500)
        drawer.wait_for(state="hidden")
        toggle.tap()
        page.set_viewport_size(dict(width=1210, height=834))
        drawer.wait_for(state="hidden")
        page.locator(".row-fluid > .col-sm-2 #scnd-nav").wait_for()
        self.assertEqual(toggle.get_attribute("aria-expanded"), "true")
        toggle.tap()
        nav.wait_for(state="hidden")
        page.set_viewport_size(dict(width=1024, height=1366))
        page.locator("#gallery-navigation #scnd-nav").wait_for(state="attached")
        self.assertFalse(nav.is_visible())
        toggle.tap()
        drawer.wait_for()
        page.set_viewport_size(dict(width=1210, height=834))
        drawer.wait_for(state="hidden")
        page.locator(".row-fluid > .col-sm-2 #scnd-nav").wait_for(state="attached")
        self.assertFalse(nav.is_visible())
        toggle.tap()
        nav.wait_for()
        self.assertEqual(nav.count(), 1)
        self.assertEqual(self.errors, [])

    def test_desktop_portrait_keeps_navigation_visible(self):
        page = self.gallery(touch=False)
        self.assertEqual(page.get_by_text(("Book " * 30).strip(), exact=True).count(), 1)
        self.assertTrue(page.locator("#title").is_visible())
        self.assertFalse(page.locator(".comic-gallery").count())
        nav = page.locator(".row-fluid > .col-sm-2 #scnd-nav")
        toggle = page.locator(".navbar #gallery-navigation-toggle")
        self.assertTrue(nav.is_visible())
        self.assertEqual(toggle.get_attribute("aria-expanded"), "true")
        self.assertEqual(page.locator("#gallery-toolbar").bounding_box()["width"], 834 - 240)
        toggle.click()
        nav.wait_for(state="hidden")
        self.assertEqual(toggle.get_attribute("aria-expanded"), "false")
        for selector in (".row-fluid > .col-sm-10", ".single", "#gallery-toolbar"):
            self.assertEqual(page.locator(selector).bounding_box()["width"], 834, selector)
        page.set_viewport_size(dict(width=1440, height=900))
        nav.wait_for()
        page.set_viewport_size(dict(width=834, height=1210))
        nav.wait_for(state="hidden")
        page.reload()
        self.assertFalse(nav.is_visible())
        page.locator("#query").press("Control+b")
        self.assertFalse(nav.is_visible())
        toggle.press("Control+b")
        nav.wait_for()
        self.assertEqual(toggle.get_attribute("aria-expanded"), "true")
        self.assertEqual(self.errors, [])

    def test_sidebar_preference_follows_navigation_to_books(self):
        page = self.gallery(touch=False)
        # Reuse the site's outer layout without any detail page markup or scripts.
        header, detail = book_page(("cbz",)).split('<div class="col-sm-10">', 1)
        scripts = detail.split('<script src=', 1)[1].split('<script type="text/template"', 1)[0]
        books = (header.replace('class="book blur"', 'class="root blur"') +
                 '<div class="col-sm-10"><div class="discover"><h2>Books</h2></div></div></div></div>'
                 '<script src=' + scripts)
        page.route("**/books", lambda route: route.fulfill(body=books, content_type="text/html"))
        toggle = page.locator(".navbar #gallery-navigation-toggle")
        toggle.click()
        page.goto("http://gallery.test/books")
        self.assertFalse(page.locator("#scnd-nav").is_visible())
        self.assertEqual(page.locator(".discover").bounding_box()["width"], 834)
        self.assertEqual(page.locator(".discover h2").bounding_box()["x"], 0)
        toggle.click()
        page.locator("#scnd-nav").wait_for()
        page.goto("http://gallery.test/")
        self.assertTrue(page.locator("#scnd-nav").is_visible())
        self.assertEqual(self.errors, [])

    def test_shortcut_returns_focus_even_without_storage(self):
        page = self.gallery(touch=False)
        page.add_init_script("""Object.defineProperty(window, "localStorage", {
            get() { throw new DOMException("Storage disabled", "SecurityError"); }
        })""")
        page.reload()
        page.locator("#nav_new a").press("Control+b")
        page.locator("#scnd-nav").wait_for(state="hidden")
        self.assertEqual(page.evaluate("document.activeElement.id"), "gallery-navigation-toggle")
        page.keyboard.press("Control+b")
        page.locator("#scnd-nav").wait_for()
        self.assertEqual(self.errors, [])

    def test_sidebar_reflows_existing_isotope_book_grid(self):
        page = self.gallery(touch=False)
        page.add_script_tag(url="/static/js/libs/plugins.js")
        page.evaluate("""() => {
            const pane = document.querySelector(".row-fluid > .col-sm-10");
            document.body.className = "root blur";
            pane.innerHTML = '<div class="discover"><div class="row"></div></div>';
            const row = pane.querySelector(".row");
            row.innerHTML = '<div class="book" style="width:180px!important;height:100px!important"></div>'.repeat(6);
            $(row).isotope({itemSelector: ".book", layoutMode: "fitRows", transitionDuration: 0});
        }""")
        # The 527px row holds two 180px covers, the 784px row holds four.
        third = page.locator(".discover .row > .book").nth(2)
        same_row = "item => item.offsetTop === item.parentElement.firstElementChild.offsetTop"
        self.assertFalse(third.evaluate(same_row))
        for first_row in (True, False):
            page.locator("#gallery-navigation-toggle").click()
            self.assertEqual(third.evaluate(same_row), first_row)
        self.assertEqual(self.errors, [])

    def test_collapsed_sidebar_respects_account_form_margins(self):
        page = self.gallery()
        for classes in ("me", "edituser admin", "newuser admin"):
            with self.subTest(classes=classes):
                page.evaluate("""classes => {
                    document.body.className = "blur sidebar-collapsed " + classes;
                    document.querySelector(".row-fluid > .col-sm-10").innerHTML =
                        '<div class="discover"><form><input class="form-control"></form></div>';
                }""", classes)
                form = page.locator(".discover").bounding_box()
                self.assertGreater(form["x"], 100)
                self.assertLessEqual(form["x"] + form["width"], 834)

    def test_sidebar_and_bootstrap_meet_at_768(self):
        page = self.gallery(touch=False)
        page.set_viewport_size(dict(width=767, height=1024))
        page.locator(".navbar-collapse #scnd-nav").wait_for(state="attached")
        self.assertTrue(page.locator(".navbar-toggle").is_visible())
        page.set_viewport_size(dict(width=768, height=1024))
        nav = page.locator(".row-fluid > .col-sm-2 #scnd-nav")
        nav.wait_for()
        self.assertFalse(page.locator(".navbar-toggle").is_visible())
        page.locator("#gallery-navigation-toggle").click()
        nav.wait_for(state="hidden")
        self.assertEqual(page.locator("#gallery-toolbar").bounding_box()["width"], 768)
        self.assertEqual(self.errors, [])

    def test_phone_uses_existing_bootstrap_menu(self):
        page = self.gallery()
        page.set_viewport_size(dict(width=390, height=844))
        nav = page.locator(".navbar-collapse #scnd-nav")
        nav.wait_for(state="attached")
        self.assertFalse(page.locator("#gallery-navigation-toggle").is_visible())
        page.locator(".navbar-toggle").tap()
        nav.wait_for()
        self.assertEqual(page.locator("#scnd-nav").count(), 1)
        self.assertEqual(self.errors, [])

    def test_phone_to_tablet_keeps_the_real_navigation_list(self):
        # Include Intention and the unmodified navbar from layout.html. Its mobile
        # breakpoint used to detach the list from the drawer on a narrow resize.
        env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
        env.filters.update(shortentitle=lambda text, length: text, url_for_other_page=str,
                           get_series_srcset=str, get_cover_srcset=str, cache_timestamp=str, last_modified=str)
        user = dict(id=11, is_authenticated=True, is_anonymous=False, role_upload=lambda: False,
                    role_admin=lambda: False, check_visibility=lambda mask: True)
        html = env.get_template("layout.html").render(
            g=dict(user=user, current_theme=1, shelves_access=[dict(id=2, name="Favorites", is_public=1)]),
            page="root", instance="Library", _=str,
            csrf_token=lambda: "", get_flashed_messages=lambda **kwargs: [],
            url_for=lambda endpoint, **kwargs: "/static/" + kwargs["filename"] if endpoint == "static" else "/" + endpoint,
            sidebar=[dict(id="new", text="Books", public=True, page="newest", link="books"),
                     dict(id="hot", text="Popular", public=True, page="hot", link="books")])
        page = self.gallery()
        page.set_viewport_size(dict(width=390, height=844))
        page.route("**/library", lambda route: route.fulfill(body=html, content_type="text/html"))
        state = dict(favorite=[], later=[], reading=[], custom=[])
        page.route("**/web.personal_shelves_api", lambda route: route.fulfill(json=state))
        page.goto("http://gallery.test/library")
        page.locator(".navbar-toggle").tap()
        page.locator(".navbar-collapse.in #nav_new a").wait_for()
        page.set_viewport_size(dict(width=834, height=1112))
        page.locator("#gallery-navigation-toggle").tap()
        page.locator("dialog[open] #scnd-nav #nav_new a").wait_for()
        self.assertEqual(page.locator("#scnd-nav").count(), 1)
        self.assertFalse(page.locator("#nav_favorite").is_visible())
        self.assertFalse(page.locator("#nav_shelf-2").is_visible())
        state["favorite"] = [1, 2]
        page.evaluate("() => window.PersonalShelves.refresh()")
        self.assertEqual(page.locator("#nav_favorite small").inner_text(), "2")
        self.assertFalse(page.locator("#nav_shelf-2").is_visible())
        page.locator("[data-group=personal] summary").tap()
        page.evaluate("() => window.PersonalShelves.refresh()")
        self.assertFalse(page.locator("#nav_favorite").is_visible())
        page.locator("[data-group=browse] > summary").tap()
        self.assertFalse(page.locator("#nav_hot").is_visible())
        page.locator("[data-group=more] summary").tap()
        self.assertTrue(page.locator("#nav_hot").is_visible())
        page.set_viewport_size(dict(width=1194, height=834))
        page.locator("#gallery-navigation").wait_for(state="hidden")
        page.locator("#gallery-navigation-toggle").tap()
        page.locator("dialog[open] #nav_hot").wait_for()
        self.assertEqual(page.locator("#scnd-nav").count(), 1)
        self.assertEqual(self.errors, [])

    def test_touch_actions_keep_reader_and_download_outside_more(self):
        page = self.gallery()
        self.assertEqual(page.locator("#readbtn").inner_text().strip(), "閱讀")
        self.assertEqual(page.locator("#readbtn").evaluate("a => getComputedStyle(a).backgroundColor"),
                         "rgb(255, 205, 73)")
        for width in (834, 1210, 390, 320):
            page.set_viewport_size(dict(width=width, height=1024))
            right = 0
            for selector in ("#add-to-shelf", "#have_read_cb", "#btnGroupDrop1cbz", "#gallery-more", "#readbtn"):
                box = page.locator(selector).bounding_box()
                self.assertGreaterEqual(min(box["width"], box["height"]), 48, selector)
                self.assertGreaterEqual(box["x"], right)
                right = box["x"] + box["width"]
                self.assertLessEqual(right, width)
        self.assertIn("web.download_link/cbz", page.locator("#btnGroupDrop1cbz").get_attribute("href"))
        page.locator("#gallery-more").tap()
        menu = page.locator("#gallery-toolbar .dropdown-menu:visible").bounding_box()
        self.assertGreaterEqual(menu["x"], 0)
        self.assertLessEqual(menu["x"] + menu["width"], 320)
        self.assertTrue(page.locator("#edit_book").is_visible())
        self.assertTrue(page.locator("#archived_cb").is_visible())
        page.keyboard.press("Escape")
        self.assertFalse(page.locator("#edit_book").is_visible())
        page.locator("#have_read_cb").tap()
        self.assertTrue(page.locator("#have_read_cb").is_checked())
        self.assertEqual(self.errors, [])

    def test_multiformat_and_permissions(self):
        page = self.gallery(("cbz", "cbr"))
        for trigger, items in (("#btnGroupDrop1", "web.download_link"), ("#read-in-browser", "web.read_book"),
                               ("#add-to-shelf", "shelf.add_to_shelf")):
            page.locator(trigger).tap()
            links = page.locator("#gallery-toolbar .dropdown-menu:visible a")
            self.assertEqual(links.count(), 1 if items.startswith("shelf") else 2)
            self.assertIn(items, links.first.evaluate("a => a.getAttribute('href') || a.dataset.href"))
            page.keyboard.press("Escape")
            self.assertEqual(links.count(), 0)
        self.assertEqual(self.errors, [])
        limited = self.gallery(editor=False, download=False)
        self.assertFalse(limited.locator("#gallery-more, #edit_book, #archived_cb, [id^=btnGroupDrop]").count())
        self.assertTrue(limited.locator("#readbtn").is_visible())
