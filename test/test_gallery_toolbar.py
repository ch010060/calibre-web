"""Touch and keyboard coverage for the caliBlur gallery with no user data."""
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1] / "cps"


def book_page(formats, editor=True, download=True, thumbnails=False):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(yesno=lambda value, yes, no: yes if value else no, get_series_srcset=str,
                       get_cover_srcset=str, cache_timestamp=str, last_modified=lambda book: 1,
                       content_page_count=lambda book: 32)

    def url_for(endpoint, **values):
        if endpoint == "static":
            return "/static/" + values["filename"]
        if "book_format" in values:
            return "/" + endpoint + "/" + values["book_format"]
        return "/" + endpoint

    user = dict(role_download=lambda: download, role_viewer=lambda: True, role_edit=lambda: editor,
                is_anonymous=False, is_authenticated=True, locale="zh_Hant_TW",
                check_visibility=lambda mask: editor, shelf=dict(all=lambda: [1]))
    page = env.get_template("detail.html").render(
        is_xhr=True, url_for=url_for, _=str, csrf_token=lambda: "",
        config={"config_content_thumbs_enabled": thumbnails},
        g=dict(user=user, shelves_access=[dict(id=1, name="Bookshelf")]),
        entry=dict(id=7, title="Book " * 30, reader_list=formats, ratings=[], languages=[],
                   data=[dict(format=f, uncompressed_size=3000) for f in formats], pubdate="0101-01-01"),
    )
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
        <div class="col-sm-10">""" + body + """</div></div></div>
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
            return route.fulfill(status=204)

        page.route("**/*", serve)
        page.goto("http://gallery.test/")
        self.assertEqual(self.errors, [])
        return page

    def test_portrait_scroll_is_restored_after_late_toolbar_layout(self):
        page = self.gallery(thumbnails=True)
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
        self.assertTrue(page.locator(".row-fluid > .col-sm-2 #scnd-nav").is_visible())
        self.assertFalse(toggle.is_visible())
        page.set_viewport_size(dict(width=1024, height=1366))
        toggle.wait_for(state="visible")
        self.assertFalse(nav.is_visible())
        self.assertEqual(nav.count(), 1)
        self.assertEqual(self.errors, [])

    def test_desktop_portrait_keeps_navigation_visible(self):
        page = self.gallery(touch=False)
        self.assertTrue(page.locator(".row-fluid > .col-sm-2 #scnd-nav").is_visible())
        self.assertFalse(page.locator("#gallery-navigation-toggle").is_visible())
        self.assertEqual(page.locator("#gallery-toolbar").bounding_box()["width"], 834 - 240)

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
