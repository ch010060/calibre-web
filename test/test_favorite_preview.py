"""Isolated cross-book preview with synthetic pages and a real gallery shell."""
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from flask import Flask, Response
from PIL import Image

if __package__:
    from .test_favorite_gallery_ui import SITE, gallery_page, serve_library, sync_playwright
    from .test_page_favorites import web
else:
    from test_favorite_gallery_ui import SITE, gallery_page, serve_library, sync_playwright
    from test_page_favorites import web


def gallery_policy():
    app = Flask(__name__)
    app.add_url_rule("/", "web.favorite_gallery", web.favorite_gallery)
    config = SimpleNamespace(config_trustedhosts="", config_use_google_drive=False)
    with app.test_request_context("/"), patch.object(web, "config", config):
        return web.add_security_headers(Response()).headers["Content-Security-Policy"]


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class FavoritePreviewUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def preview(self, width=1440, slow=False, png=False, fallback=False):
        page = self.browser.new_page(viewport=dict(width=width, height=900), has_touch=True)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])
        items = [
            dict(id=i, book=i, format="cbz", page=i, wide=i % 2 == 0, title=f"Title {i}", author="Writer",
                 cover="/cover/1", gallery=f"/book/{i}", thumb=f"/cover/{i}",
                 original=f"/original/{i}", reader=f"/reader?favorite={i}")
            for i in range(1, 101)
        ]
        self.requests = []
        self.changes = []
        resume = {"1:cbz": {"page": 150, "url": "/read/1/cbz?source=favorites"},
                  "2:cbz": {"page": 2, "url": "/read/2/cbz?source=favorites"}}
        policy = gallery_policy()
        if fallback:
            page.add_init_script("window.Worker = undefined")

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                return route.fulfill(body=gallery_page(items, resume), content_type="text/html",
                                     headers={"Content-Security-Policy": policy})
            if route.request.method == "POST":
                self.changes.append((path, route.request.post_data_json))
            if path.startswith("/original/"):
                number = int(path.split("/")[-1])
                self.requests.append(number)
                if png:
                    image = BytesIO()
                    Image.new("RGB", (2000, 1200), "#376e99").save(image, "PNG")
                    return route.fulfill(content_type="image/png", body=image.getvalue())
                if number == 100 and self.requests.count(100) == 1:
                    return route.fulfill(status=404)
                size = 400 if number % 2 == 0 else 120
                return route.fulfill(content_type="image/svg+xml", body=(
                    f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="240">'
                    '<rect width="100%" height="100%" fill="#376e99"/></svg>'))
            if path == "/remove":
                items.pop(0)
                return route.fulfill(json={"undo": "once"})
            if path == "/undo":
                return route.fulfill(json={"id": 200})
            if path == "/web.personal_shelves_api":
                return route.fulfill(json=dict(favorite=[], later=[], reading=[], custom=[]))
            return serve_library(route, "")

        if slow:
            page.add_init_script("""{
                const originalFetch = window.fetch;
                window.fetch = (url, opts) => {
                    if (url !== "/original/1") return originalFetch(url, opts);
                    return new Promise((resolve, reject) => opts.signal.addEventListener("abort", () => {
                        window.initialCancelled = true;
                        reject(opts.signal.reason);
                    }));
                };
            }""")
        page.route("**/*", serve)
        page.goto(SITE)
        self.assertEqual(self.requests, [])
        page.locator("#fg-preview").tap()
        return page

    def test_keyboard_virtual_strip_and_preload(self):
        page = self.preview()
        image = page.locator("#fp-original img")
        image.wait_for()
        self.assertEqual(image.evaluate("el => getComputedStyle(el).objectFit"), "contain")
        self.assertTrue(image.evaluate("el => el.clientWidth === el.parentElement.clientWidth"))
        self.assertLess(page.locator("#fp-film button").count(), 24)
        self.assertEqual(page.locator("#fp-resume").text_content(), "繼續第 150 頁")
        self.assertEqual(page.locator("#fp-resume").get_attribute("href"), "/read/1/cbz?source=favorites")
        self.assertEqual(page.locator("#fp-reader").get_attribute("href"), "/reader?favorite=1")
        page.keyboard.press("ArrowRight")
        page.locator('#fp-original img[alt^="Title 2 "]').wait_for()
        self.assertTrue({1, 2}.issubset(self.requests))
        self.assertLessEqual(set(self.requests), {1, 2, 3})
        self.assertEqual(page.locator("#fp-reader").get_attribute("href"), "/reader?favorite=2")
        self.assertEqual(page.locator("#fp-gallery").get_attribute("href"), "/book/2")
        self.assertTrue(page.locator("#fp-resume").is_hidden())
        self.assertIsNone(page.locator("#fp-resume").get_attribute("href"))
        page.keyboard.press("End")
        page.locator("#fp-retry").click()
        page.locator('#fp-original img[alt^="Title 100 "]').wait_for()
        page.locator("#fp-next").click()
        page.locator('#fp-original img[alt^="Title 1 "]').wait_for()
        page.keyboard.press("ArrowLeft")
        page.locator('#fp-original img[alt^="Title 100 "]').wait_for()
        page.keyboard.press("Escape")
        self.assertTrue(page.locator("#favorite-preview").is_hidden())
        self.assertEqual(image.count(), 0)
        self.assertEqual(self.changes, [])

    def test_worker_downscale_and_native_fallback(self):
        page = self.preview(png=True)
        canvas = page.locator("#fp-original canvas")
        canvas.wait_for()
        self.assertEqual(canvas.evaluate(
            "c => [...c.getContext('2d').getImageData(1,1,1,1).data]"), [55, 110, 153, 255])
        self.assertLess(canvas.evaluate("c => c.width"), 2000)
        page.set_viewport_size(dict(width=834, height=1100))
        page.wait_for_function("document.querySelector('#fp-original canvas')?.width < 834")
        self.assertEqual(self.changes, [])
        page.keyboard.press("Escape")
        page = self.preview(png=True, fallback=True)
        image = page.locator("#fp-original img")
        image.wait_for()
        self.assertEqual(image.evaluate("img => img.naturalWidth"), 2000)
        self.assertEqual(self.changes, [])

    def test_rapid_navigation_cancels_stale_image(self):
        page = self.preview(slow=True)
        page.evaluate("""() => {
            document.querySelector('#fp-next').click();
            document.querySelector('#fp-next').click();
            document.querySelector('#fp-next').click();
        }""")
        page.locator('#fp-original img[alt^="Title 4 "]').wait_for()
        self.assertTrue(page.evaluate("window.initialCancelled"))
        self.assertEqual(page.locator("#fp-count").text_content(), "4 / 100")
        page.locator('#fp-film [data-index="2"]').tap()
        page.locator('#fp-original img[alt^="Title 3 "]').wait_for()
        page.locator("[data-close]").first.tap()
        self.assertEqual(page.locator("#fp-film button").count(), 0)
        self.assertEqual(self.changes, [])

    def test_touch_swipe_removal_and_undo(self):
        page = self.preview(width=390)
        page.locator("#fp-original img").wait_for()
        self.assertTrue(page.locator("#favorite-preview").evaluate("el => el.scrollWidth <= el.clientWidth"))
        client = page.context.new_cdp_session(page)
        page.evaluate("""() => {
            window.gestures = [];
            for (const event of ['pointerdown', 'pointerup', 'pointercancel', 'click']) {
                document.addEventListener(event, e => gestures.push([
                    e.type, e.target.closest('button')?.id, e.clientX, e.clientY, Math.round(e.timeStamp)
                ]), true);
            }
        }""")

        def swipe(x1, x2):
            # Give each gesture a duration. Instant CDP flings can consume the next tap.
            for kind, x in (("touchStart", x1), ("touchMove", (x1 + x2) / 2), ("touchMove", x2), ("touchEnd", None)):
                client.send("Input.dispatchTouchEvent", {
                    "type": kind, "touchPoints": [] if x is None else [{"x": x, "y": 300}]
                })
                if x is not None:
                    page.wait_for_timeout(80 if x != x2 else 180)

        swipe(305, 90)
        page.locator('#fp-original img[alt^="Title 2 "]').wait_for()
        swipe(90, 305)
        page.locator('#fp-original img[alt^="Title 1 "]').wait_for()
        client.detach()
        page.wait_for_timeout(400)
        try:
            with page.expect_response("**/remove"):
                page.locator("#fp-remove").tap()
        except Exception:
            print("Preview gestures", page.evaluate("window.gestures"))
            raise
        self.assertTrue(page.locator("#favorite-preview").is_hidden())
        with page.expect_navigation():
            page.locator("#fg-notice button").tap()
        self.assertEqual(self.changes, [("/remove", {"id": 1}), ("/undo", {"undo": "once"})])
