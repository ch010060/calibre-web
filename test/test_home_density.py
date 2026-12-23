"""Personal home layout and account-scoped, responsive cover sizing."""
from datetime import datetime, timedelta
from unittest import TestCase, skipUnless
from urllib.parse import urlsplit

from sqlalchemy import text

if __package__:
    from . import test_personal_home as fixture
    from .test_library_controls import SITE, serve_library, sync_playwright
else:
    import test_personal_home as fixture
    from test_library_controls import SITE, serve_library, sync_playwright

from cps import ub


@skipUnless(sync_playwright, "Browser probes need Playwright")
class HomeDensityTest(TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.webkit = pw.webkit
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.base = fixture.HomeTest()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.posts = []
        self.reject_next_size = False
        for key in range(1, 13):
            self.base.session.add(ub.ComicHistory(
                user_id=1, book_id=key, format="cbz", visit=key, sequence=key, page=key + 1,
                total=48, finished=False, updated_at=datetime.utcnow() - timedelta(minutes=key)))
        self.base.session.commit()

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == "/ajax/personal-home":
            body = route.request.post_data_json
            self.posts.append(body)
            if self.reject_next_size and body["action"] == "size":
                self.reject_next_size = False
                return route.fulfill(status=409, json={})
            reply = self.base.client.post(path, json=body)
            return route.fulfill(status=reply.status_code, json=reply.json)
        if path in ("/", "/reading-history"):
            return route.fulfill(body=self.base.client.get(path).data, content_type="text/html")
        return serve_library(route, "")

    def visit(self, width, height, touch=False):
        page = self.browser.new_page(viewport=dict(width=width, height=height), has_touch=touch)
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        self.addCleanup(self.assertEqual, errors, [])
        page.set_default_timeout(4000)
        page.add_init_script("localStorage.setItem('caliBlur.sidebar.1.landscape', 'collapsed')")
        page.route("**/*", self.serve)
        page.goto(SITE)
        page.locator(".ph-count").wait_for()
        return page

    def test_first_touch_tour_and_replay(self):
        self.base.session.query(ub.User).filter_by(id=1).update({"tour_seen": 0})
        self.base.session.commit()
        page = self.visit(390, 844, True)
        saves = []

        def save(route):
            saves.append(route.request.post_data_json)
            route.fulfill(json={"ok": True})

        page.route("**/web.complete_tour", save)
        tour = page.locator("#operation-tour")
        tour.wait_for()
        self.assertIn("繼續", tour.locator("h2").inner_text())
        for step in range(1, 8):
            self.assertEqual(tour.locator(".ot-count").inner_text(), f"{step} / 7")
            self.assertEqual(tour.locator(".ot-history").is_visible(), step == 3)
            self.assertEqual(tour.locator(".ot-languages").is_visible(), step == 6)
            if step == 6:
                self.assertIn("書籍語言標示", tour.locator("#tour-text").inner_text())
                self.assertEqual(tour.locator(".book-language-flag:visible").all_text_contents(), ["中文", "日文"])
            if step == 3:
                self.assertIn("下箭頭", tour.locator("#tour-text").inner_text())
                self.assertIn("清除全部", tour.locator("#tour-text").inner_text())
            tour.locator("[data-tour-next]").tap()
        tour.wait_for(state="hidden")
        page.locator("#home-tour-help").tap()
        tour.locator("[data-tour-skip]").tap()
        tour.wait_for(state="hidden")
        self.assertEqual(saves, [{"kind": "home", "device": "touch"}])
        page.goto(SITE + "/reading-history")
        self.assertEqual(tour.count(), 0)

    def test_tour_tracks_desktop_width_and_phone_rotation_without_restarting(self):
        desktop = [(700, 900, "below"), (900, 900, "left"), (900, 1440, "left"),
                   (900, 650, "left"), (700, 650, "below")]
        phone = [(390, 844, "below"), (844, 390, "left"), (390, 844, "below")]
        for touch, layouts in [(False, desktop), (True, phone)]:
            with self.subTest(touch=touch):
                width, height, _ = layouts[0]
                page = self.visit(width, height, touch)
                page.emulate_media(reduced_motion="reduce")
                page.locator("#home-tour-help").click()
                page.locator('.ot-card[data-step="1"][data-side="below"]').wait_for()
                for _ in range(4):
                    page.locator("[data-tour-next]").click()
                for w, h, side in layouts:
                    page.set_viewport_size(dict(width=w, height=h))
                    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
                    page.locator(f'.ot-card[data-step="5"][data-side="{side}"]').wait_for()
                    card = page.locator(".ot-card").bounding_box()
                    target = page.locator(".ph-settings").bounding_box()
                    if side == "left":
                        self.assertLess(card["x"] + card["width"], target["x"])
                    else:
                        self.assertGreater(card["y"], target["y"] + target["height"])
                    self.assertLessEqual(card["y"] + card["height"], h)
                page.keyboard.press("Escape")

    def test_desktop_history_example_does_not_access_history(self):
        page = self.visit(1440, 900)
        requests = []
        def record(route):
            requests.append(route.request.method)
            route.fulfill(json={})

        history = page.locator("#library-nav form[data-history]").get_attribute("data-history")
        page.route("**" + history + "**", record)
        page.locator("#home-tour-help").click()
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowRight")
        page.locator(".ot-history").wait_for()
        self.assertIn("滑鼠", page.locator("#tour-text").inner_text())
        self.assertIn("移除單筆", page.locator("#tour-text").inner_text())
        page.keyboard.press("Escape")
        self.assertEqual(requests, [])

    def add_suggestions(self):
        with self.base.engine.begin() as conn:
            for key in range(34, 105):
                conn.execute(text("INSERT INTO books(id,title,timestamp) VALUES(:k,:title,:k)"),
                             {"k": key, "title": "Example %d journal" % key})
                conn.execute(text("INSERT INTO data VALUES(:k,'CBZ')"), {"k": key})

    def test_refresh_rotates_only_visible_suggestions(self):
        self.add_suggestions()
        page = self.visit(390, 844, True)
        rail = page.locator("[data-kind=suggested] .ph-rail")
        rail.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
        visible = []
        for _ in range(4):
            cards = rail.locator("article")
            ids = cards.evaluate_all("items => items.map(el => Number(el.dataset.book))")
            self.assertTrue(set(ids).isdisjoint(k for batch in visible[:3] for k in batch))
            visible.insert(0, ids[:2])
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            page.locator(".ph-refresh").tap()
            page.wait_for_function("id => document.querySelector('[data-suggestion]').dataset.book !== id",
                                   arg=str(ids[0]))
            request = next(p for p in reversed(self.posts) if p["action"] == "refresh")
            self.assertEqual(request["batches"], visible[:3])

    def test_sync_rotates_departing_suggestions_once(self):
        self.add_suggestions()
        page = self.visit(390, 844, True)
        rail = page.locator("[data-kind=suggested] .ph-rail")
        rail.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")

        def visible():
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            return rail.locator("article").evaluate_all("items => items.slice(0,2).map(el => Number(el.dataset.book))")

        first = visible()
        page.locator(".ph-refresh").tap()
        page.wait_for_function("id => document.querySelector('[data-suggestion]').dataset.book !== id", arg=str(first[0]))
        second = visible()
        shelves = self.base.post("shelves", batches=[second, first]).json
        third = [b["id"] for b in shelves["shelves"]["suggested"][:2]]

        def restore(route):
            if route.request.post_data_json.get("action") != "shelves":
                return route.fallback()
            route.fulfill(json=shelves)

        page.route("**/ajax/personal-home", restore)
        for _ in range(2):
            with page.expect_response(lambda r: r.url.endswith("/ajax/personal-home") and
                                      r.request.post_data_json["action"] == "shelves"):
                page.evaluate("window.dispatchEvent(new Event('calibre-comic-return'))")
            page.wait_for_function("id => document.querySelector('[data-suggestion]').dataset.book === id", arg=str(third[0]))
            self.assertEqual(visible(), third)
        with page.expect_request(lambda req: req.url.endswith("/ajax/personal-home") and
                                 req.post_data_json["action"] == "refresh") as request:
            page.locator(".ph-refresh").tap()
        self.assertEqual(request.value.post_data_json["batches"], [third, second, first])

    def test_webkit_scroll_and_rotation_preserve_exposed_cards(self):
        self.browser = self.webkit.launch()
        self.addCleanup(self.browser.close)
        self.add_suggestions()
        page = self.visit(390, 844, True)
        rail = page.locator("[data-kind=suggested] .ph-rail")
        ids = rail.locator("article").evaluate_all("items => items.map(el => Number(el.dataset.book))")
        # WebKit may have already exposed the first two on initial layout.
        rail.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        with page.expect_request(lambda req: req.url.endswith("/ajax/personal-home") and
                                 ids[5] in req.post_data_json.get("ids", [])):
            rail.evaluate("el => el.scrollTo({left:el.scrollWidth,behavior:'instant'})")
        page.set_viewport_size(dict(width=844, height=390))
        page.wait_for_function("() => Number(document.querySelector('#ph-content').style.getPropertyValue('--visible')) > 2")
        rail.evaluate("el => el.scrollIntoView({block:'center',behavior:'instant'})")
        page.locator(".ph-refresh").tap()
        page.wait_for_function("id => document.querySelector('[data-suggestion]').dataset.book !== id", arg=str(ids[0]))
        batch = next(p["batches"][0] for p in self.posts if p["action"] == "refresh")
        self.assertTrue(set(ids[:2] + ids[4:6]).issubset(batch))
        self.assertTrue(set(batch).issubset(ids[:6]))
        with page.expect_request(lambda req: req.url.endswith("/ajax/personal-home") and
                                 req.post_data_json["action"] == "shelves") as sync:
            page.evaluate("window.dispatchEvent(new Event('calibre-comic-return'))")
        self.assertEqual(sync.value.post_data_json["batches"], [batch])

    def test_preview_and_persistence(self):
        page = self.visit(1440, 900)
        button = page.locator(".ph-count")
        slider = page.locator(".ph-range input")
        rail = page.locator(".ph-rail").first
        card = rail.locator("article").first
        button.click()
        original = int(slider.input_value())
        slider.press("End")
        maximum = int(slider.input_value())
        self.assertGreater(maximum, original)
        self.assertLessEqual(maximum, 12)
        self.assertAlmostEqual(card.bounding_box()["width"], 125, delta=2)
        self.assertTrue(card.locator(".ph-status").is_visible())
        self.assertGreaterEqual(card.locator(".ph-btn").bounding_box()["height"], 44)
        slider.press("Escape")
        self.assertFalse(slider.is_visible())
        self.assertFalse(any(p["action"] == "size" for p in self.posts))
        button.click()
        self.assertEqual(int(slider.input_value()), original)
        slider.press("End")
        self.reject_next_size = True
        page.locator(".ph-size-actions .ph-resume").click()
        page.locator("#ph-toast").wait_for()
        self.assertTrue(slider.is_visible())
        page.locator(".ph-size-actions .ph-resume").click()
        slider.wait_for(state="hidden")
        page.reload()
        button.click()
        self.assertEqual(int(slider.input_value()), maximum)
        self.assertEqual(self.base.payload(uid=2)["sizes"], {})
        self.assertEqual(set(self.base.payload()["sizes"]), {"desktop"})
        page.locator(".ph-size-actions button").first.click()
        self.assertEqual(int(slider.input_value()), original)
        page.locator(".ph-size-actions .ph-resume").click()
        slider.wait_for(state="hidden")
        self.assertEqual(self.base.payload()["sizes"], {"desktop": 0})
        page.goto(SITE + "/reading-history")
        self.assertEqual(button.count(), 0)
        self.assertTrue(page.locator(".ph-thumb img").first.get_attribute("src"))

    def test_webkit_resizes_without_observer_errors(self):
        self.browser = self.webkit.launch()
        self.addCleanup(self.browser.close)
        page = self.visit(390, 844, touch=True)
        for width in (390, 767, 768, 844, 1440, 390):
            page.set_viewport_size(dict(width=width, height=900))
            page.wait_for_function("""() => {
                const content = document.querySelector('#ph-content');
                const width = content.clientWidth;
                const expected = width > 1130 ? 5 : width > 755 ? 4 : width > 555 ? 3 : 2;
                return Number(content.style.getPropertyValue('--visible')) === expected;
            }""")
            page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_touch_and_rotation(self):
        for w, h, limit, device in [(1024, 1366, 8, "tablet"), (390, 844, 3, "phone")]:
            page = self.visit(w, h, True)
            page.locator(".ph-count").tap()
            slider = page.locator(".ph-range input")
            slider.press("End")
            self.assertEqual(int(slider.input_value()), limit)
            page.locator(".ph-range button").first.tap()
            self.assertEqual(int(slider.input_value()), limit - 1)
            page.locator(".ph-range button").last.tap()
            page.locator(".ph-size-actions .ph-resume").tap()
            slider.wait_for(state="hidden")
            self.assertIn(device, self.base.payload()["sizes"])
            page.set_viewport_size(dict(width=h, height=w))
            page.locator(".ph-count").tap()
            page.wait_for_function("n => Number(document.querySelector('.ph-range input').max) > n", arg=limit)
            self.assertGreater(int(slider.input_value()), limit)
            self.assertGreaterEqual(page.locator(".ph-rail article").first.bounding_box()["width"], 111.5)
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            page.locator(".ph-size-actions button").nth(1).tap()
            page.locator(".ph-settings").tap()
            layout = self.base.payload()["settings"]
            layout["focus"] = not layout["focus"]
            self.assertEqual(self.base.post("settings", settings=layout).status_code, 200)
            page.locator(".ph-panel .ph-range input").press("Home")
            with page.expect_navigation():
                page.locator(".ph-footer .ph-resume").tap()
            saved = next(p for p in reversed(self.posts) if p["action"] in ("settings", "size"))
            self.assertEqual((saved["action"], saved["device"]), ("size", device))
            self.assertEqual(self.base.payload()["settings"], layout)
            self.assertGreater(self.base.payload()["sizes"][device], 150)
        self.assertEqual(set(self.base.payload()["sizes"]), {"tablet", "phone"})
