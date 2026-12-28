"""Single-book page stars and saved-page filtering with generated thumbnails."""
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from jinja2 import ChoiceLoader, Environment, FileSystemLoader

if __package__:
    from . import test_gallery_toolbar as gallery
else:
    import test_gallery_toolbar as gallery

ROOT = Path(__file__).resolve().parents[1] / "cps"


@unittest.skipUnless(gallery.sync_playwright, "Browser probes need Playwright")
class DetailPageFavoritesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gallery.GalleryToolbarTest.setUpClass.__func__(cls)

    def open_gallery(self, fragment="", width=834):
        env = Environment(loader=ChoiceLoader([FileSystemLoader(ROOT / "templates"),
                                             FileSystemLoader(gallery.ROOT / "templates")]), autoescape=True)
        env.globals.update(page_favorites_url="/favorites")
        with patch.object(gallery, "Environment", return_value=env):
            html = gallery.book_page(["cbz"], thumbnails=True, title="Archive", pages=80)
        self.items = {p: dict(page=p, id=100 + p, name=f"{p}.png", wide=p == 31) for p in (31, 3)}
        self.writes = []
        self.requests = []
        page = self.browser.new_page(viewport={"width": width, "height": 1000}, has_touch=width < 1000)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertFalse, errors)

        def serve(route):
            path = urlsplit(route.request.url).path
            self.requests.append(path)
            if path == "/":
                return route.fulfill(body=html, content_type="text/html")
            if path.startswith("/static/"):
                file = ROOT / path.lstrip("/")
                return route.fulfill(path=file if file.exists() else gallery.ROOT / path.lstrip("/"))
            if path == "/favorites":
                token = None
                if route.request.method == "POST":
                    data = route.request.post_data_json
                    self.writes.append(data)
                    p = 31 if "undo" in data else data["pages"][0]["page"]
                    if "undo" in data or data["active"]:
                        self.items[p] = dict(page=p, id=100 + p, name=f"{p}.png")
                    else:
                        self.items.pop(p)
                        token = "restore"
                return route.fulfill(json={"items": list(self.items.values()), "revision": "one", "undo": token})
            return route.fulfill(content_type="image/svg+xml", body=(
                '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="460">'
                '<rect width="320" height="460" fill="#456"/></svg>'))

        page.route("**/*", serve)
        page.goto("http://gallery.test/" + fragment)
        page.locator("#favorite-pages [role=group] button:enabled").nth(1).wait_for()
        return page

    def test_unchanged_return_preserves_saved_thumbnails_but_same_count_swap_refreshes(self):
        page = self.open_gallery("#favorite-pages")
        star = page.locator(".wide-page .page-star")
        star.focus()
        page.evaluate("""() => {
            const grid = document.querySelector('#thumbs-grid');
            window.images = [...grid.querySelectorAll('img')];
            window.refreshSaved = () => new Promise(resolve => {
                grid.addEventListener('gallery-saved-pages', () => resolve(), {once: true});
                dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
            });
        }""")
        self.assertEqual(page.evaluate("images.length"), 2)
        page.evaluate("refreshSaved()")
        self.assertEqual(self.requests.count("/favorites"), 2)
        self.assertTrue(page.evaluate("images.every(img => img.isConnected)"))
        self.assertTrue(star.evaluate("el => el === document.activeElement"))
        self.items.pop(31)
        self.items[9] = dict(page=9, id=109, name="9.png", wide=False)
        page.evaluate("refreshSaved()")
        self.assertEqual(page.locator(".thumb-page-number").all_text_contents(), ["3", "9"])
        self.assertEqual(self.writes, [])

    def test_return_during_pending_query_rechecks_afterwards(self):
        page = self.open_gallery("#favorite-pages")
        held = []
        page.route("**/favorites", lambda route: held.append(route), times=1)
        with page.expect_request("**/favorites"):
            page.evaluate("dispatchEvent(new Event('calibre-comic-return'))")
        page.evaluate("dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
        stale = list(self.items.values())
        self.items.pop(31)
        held[0].fulfill(json={"items": stale, "revision": "one"})
        page.locator(".thumb-page-number").nth(1).wait_for(state="detached")
        self.assertEqual(page.locator(".thumb-page-number").all_text_contents(), ["3"])

    def test_deep_link_uses_original_ordinals_without_loading_other_previews(self):
        page = self.open_gallery("#favorite-pages")
        self.assertEqual(page.locator(".thumb-page-number").all_text_contents(), ["3", "31"])
        self.assertEqual(page.locator(".wide-page a").get_attribute("href"), "/web.read_book/cbz?favorite=131")
        self.assertNotIn("/web.page_thumb/7/1", self.requests)
        page.locator(".wide-page .page-star").tap()
        page.locator("#favorite-pages [role=status] button").tap()
        page.locator("#thumbs-grid a[data-page='31']").wait_for()
        self.assertFalse(self.writes[0]["active"])
        self.assertEqual(self.writes[1], dict(revision="one", undo="restore"))
        self.assertEqual(self.writes[0]["pages"], [dict(name="31.png", page=31)])
        self.assertTrue(page.url.endswith("#favorite-pages"))

    def test_all_pages_batch_and_history_refresh(self):
        page = self.open_gallery(width=1440)
        self.assertEqual(page.locator("#thumbs-grid a").count(), 28)
        page.locator("#thumbs-next").click()
        page.locator("#thumbs-grid a[data-page='29'] + .page-star").click()
        page.locator("#thumbs-grid a[data-page='29'] + .page-star[aria-pressed=true]").wait_for()
        self.assertEqual(self.writes[0]["pages"], [dict(name=None, page=29)])
        page.locator("#favorite-pages [role=group] button").last.click()
        self.assertEqual(page.locator(".thumb-page-number").all_text_contents(), ["3", "29", "31"])
        self.items.clear()
        page.evaluate("dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
        page.locator("#thumbs-grid a").first.wait_for(state="detached")
        page.locator("#favorite-pages [role=group] button").first.click()
        self.assertEqual(page.locator("#thumbs-grid a").count(), 28)
        self.assertEqual(page.url, "http://gallery.test/")
