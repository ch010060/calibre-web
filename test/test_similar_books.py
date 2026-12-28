"""Render the gallery and paged recommendations without user data or network access."""
import unittest
from urllib.parse import parse_qs, urlsplit

from flask import Flask, g, render_template, request

if __package__:
    from .test_gallery_toolbar import ROOT, book_page, sync_playwright
else:
    from test_gallery_toolbar import ROOT, book_page, sync_playwright


def card(number):
    return dict(id=number, title="Portrait " + str(number) + " 試閱" * 12, author="畫師", lang="jpn",
                kind="畫集", pages=120, reason="同系列", url=f"/book/{number}", cover=f"/cover/{number}")


def fixture():
    app = Flask(__name__, template_folder=str(ROOT / "templates"))
    app.jinja_env.filters.update(shortentitle=lambda value, length: value, url_for_other_page=str,
                                 get_series_srcset=str, get_cover_srcset=str, cache_timestamp=str, last_modified=str)
    app.add_url_rule("/book/<int:book_id>", "web.show_book")
    app.add_url_rule("/book/<int:book_id>/similar", "web.similar_books")
    app.url_build_error_handlers.append(lambda error, endpoint, values: "/" + endpoint)
    return app


def results_page(app, url):
    with app.test_request_context(url):
        g.user = dict(id=1, locale="zh_Hant_TW", is_authenticated=True, is_anonymous=False,
                      role_upload=lambda: False, role_admin=lambda: False, role_viewer=lambda: True,
                      check_visibility=lambda mask: True)
        g.current_theme = 1
        g.shelves_access = []
        page = int(request.args.get("page", "1"))
        empty = request.args.get("q") == "empty"
        start = page * 24
        results = dict(books=[] if empty else [card(start + i) for i in range(24)],
                       counts=dict(authors=1, same=2, similar=96), total=0 if empty else 96,
                       lane=request.args.get("lane", "similar"), page=page, pages=1 if empty else 4,
                       languages=["jpn"], kinds=["畫集"])
        return render_template("similar_books.html", source=card(7), results=results, page="similar_books",
                               title="Summer", instance="Calibre-Web", _=str, csrf_token=lambda: "",
                               sidebar=[dict(id="new", text="Books", public=True, page="newest", link="books")])


class SimilarBooksTest(unittest.TestCase):
    def test_empty_and_escaped_query(self):
        app = fixture()
        self.assertIn("沒有符合條件", results_page(app, "/book/7/similar?q=empty"))
        rendered = results_page(app, "/book/7/similar?q=%22%3E%3Cscript%3E")
        self.assertNotIn('"><script>', rendered)
        self.assertIn("&lt;script&gt;", rendered)

    @unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
    def test_back_and_filters(self):
        with sync_playwright() as pw:
            for engine in (pw.chromium, pw.webkit):
                with self.subTest(engine=engine.name):
                    mobile = engine.name == "webkit"
                    browser = engine.launch(**({} if mobile else {"channel": "chrome"}))
                    try:
                        self.exercise(browser, mobile)
                    finally:
                        browser.close()

    def exercise(self, browser, mobile):
        app = fixture()
        size = dict(width=393, height=852) if mobile else dict(width=1440, height=900)
        page = browser.new_page(viewport=size, is_mobile=mobile, has_touch=mobile)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(6000)
        state = dict(status="new", page=0, total=6)
        gallery = book_page(["cbz"], thumbnails=True, title="Summer", pages=6, hub=state, discovery=True)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.path == "/book/7":
                return route.fulfill(content_type="text/html", body=gallery)
            if url.path == "/web.discovery/7":
                return route.fulfill(json=dict(authors=[dict(name="畫師", id=2, count=1, books=[card(8)])],
                                               same=[card(9)], similar=[card(10)], more=dict(same=False, similar=False)))
            if url.path == "/web.gallery_status":
                return route.fulfill(json=state)
            if url.path == "/web.reader_next":
                return route.fulfill(json=dict(items=[dict(id=i, gallery=f"/book/{i}", title=str(i),
                                                           cover=f"/cover/{i}") for i in range(72, 96)]))
            if url.path == "/favorites":
                return route.fulfill(json=dict(items=[], revision="1"))
            if url.path == "/web.personal_shelves_api":
                return route.fulfill(json=dict(favorite=[], later=[], reading=[], custom=[]))
            if url.path == "/book/7/similar":
                return route.fulfill(content_type="text/html", body=results_page(app, route.request.url),
                                     headers={"Cache-Control": "private, no-store"})
            if url.path.startswith("/book/"):
                book = gallery.replace('data-book-id="7"', f'data-book-id="{url.path.split("/")[-1]}"')
                return route.fulfill(content_type="text/html", body=book +
                                     '<script src="/static/js/reading-source.js" data-account="1"></script>')
            if url.path.startswith("/static/"):
                return route.fulfill(path=ROOT / url.path.lstrip("/"))
            if route.request.resource_type == "image":
                return route.fulfill(content_type="image/svg+xml",
                                     body='<svg xmlns="http://www.w3.org/2000/svg" width="300" height="460"/>')
            route.fulfill(status=204)

        page.route("**/*", serve)
        page.goto("http://gallery.test/book/7")
        page.locator(".gh-discover").scroll_into_view_if_needed()
        for index, lane in enumerate(("authors", "same", "similar")):
            page.locator(".gh-switches button").nth(index).click()
            self.assertEqual(page.locator(".gh-similar").get_attribute("href"),
                             f"http://gallery.test/book/7/similar?account=1&lane={lane}")
        page.click(".gh-similar")
        page.wait_for_selector("#similar-books")
        self.assertEqual(page.locator(".sb-tabs [aria-current]").count(), 1)
        self.assertEqual(page.locator(".sb-grid a").count(), 24)
        for width, height in ((320, 700), (768, 1024), (1024, 1366), (1366, 1024), (size["width"], size["height"])):
            page.set_viewport_size(dict(width=width, height=height))
            self.assertTrue(page.locator(".sb-grid img").first.evaluate("i => i.clientWidth === i.parentElement.clientWidth"))
            for node in (".col-sm-10", ".sb-filters", ".sb-tabs", ".sb-pager", ".sb-grid"):
                self.assertLessEqual(page.locator(node).evaluate("e=>e.scrollWidth-e.clientWidth"), 1, (node, width))
        page.fill(".sb-filters [type=search]", "A & B")
        for key, value in (("lang", "jpn"), ("kind", "畫集"), ("ai", "0"), ("sort", "pages")):
            page.select_option(".sb-filters select[name=" + key + "]", value)
        page.click(".sb-filters button")
        page.wait_for_url("**/*sort=pages")
        page.click(".sb-summary a")
        page.wait_for_selector('#similar-books[data-dense="1"]')
        page.fill(".sb-pager [name=page]", "3")
        page.click(".sb-pager button")
        page.wait_for_url("**/*page=3")
        params = dict(account=["1"], lane=["similar"], page=["3"], q=["A & B"], lang=["jpn"],
                      kind=["畫集"], ai=["0"], dense=["1"], sort=["pages"])
        self.assertEqual(parse_qs(urlsplit(page.url).query), params)
        for rel, target in (("next", "4"), ("prev", "2")):
            href = page.locator(f"[rel={rel}]").get_attribute("href")
            self.assertEqual(parse_qs(urlsplit(href).query), dict(params, page=[target]))
        card_link = page.locator('[data-book-id="92"]')
        position = "e => e.getBoundingClientRect().top"
        card_link.evaluate("e=>e.scrollIntoView({block: 'center'})")
        before = card_link.evaluate(position)
        card_link.click()
        page.wait_for_url("**/book/92")
        source = page.evaluate("CalibreReadingSource.current(92)")
        self.assertEqual(source["ids"], list(range(72, 96)))
        self.assertEqual(source["index"], 20)
        self.assertTrue(source["hasMore"])
        self.assertIn("題材相似", page.inner_text(".gh-back"))
        page.click(".gh-order a[href='/book/93']")
        page.wait_for_url("**/book/93")
        page.click(".gh-back")
        page.wait_for_selector('[data-book-id="92"]:focus')
        self.assertAlmostEqual(card_link.evaluate(position), before, delta=2)
        card_link.click()
        page.wait_for_url("**/book/92")
        page.go_back()
        page.wait_for_selector('[data-book-id="92"]:focus')
        self.assertAlmostEqual(card_link.evaluate(position), before, delta=2)
        self.assertEqual(parse_qs(urlsplit(page.url).query), params)
        self.assertIsNone(page.evaluate("sessionStorage.getItem('similar-return')"))
        # Simulate a lost WebKit history entry with an unrelated fallback.
        for mismatch in (dict(account="2"), dict(time=1), dict(path="/other")):
            page.evaluate("""() => window.addEventListener('click',
                             () => history.replaceState(null, ''), {once: true})""")
            card_link.click()
            page.wait_for_url("**/book/92")
            page.evaluate("""change => {
                const anchor = JSON.parse(sessionStorage.getItem('similar-return'));
                sessionStorage.setItem('similar-return', JSON.stringify({...anchor, ...change}));
            }""", mismatch)
            page.go_back()
            page.wait_for_selector("#similar-books")
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            self.assertFalse(card_link.evaluate("e=>e===document.activeElement"))
            self.assertIsNone(page.evaluate("sessionStorage.getItem('similar-return')"))
        self.assertEqual(errors, [])
