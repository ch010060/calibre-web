"""Restored home pages revalidate in place, including the current account."""
from datetime import datetime
from unittest import TestCase, skipUnless
from unittest.mock import patch

if __package__:
    from . import test_home_density as fixture, test_personal_home as personal
else:
    import test_home_density as fixture
    import test_personal_home as personal


class HomeRefreshTest(TestCase):
    def test_previous_batch_is_limited_to_current_account_and_visible_books(self):
        site = fixture.HomeDensityTest()
        self.addCleanup(site.doCleanups)
        site.setUp()
        site.add_suggestions()
        base = site.base
        ids = [b["id"] for b in base.payload()["shelves"]["suggested"]]
        base.post("expose", ids=ids)
        base.post("dismiss", id=ids[1])
        base.denied.add(ids[0])
        base.session.add(personal.ub.PersonalShelf(user_id=1, book_id=ids[2], favorite_at=datetime.utcnow()))
        base.session.add(personal.ub.ComicHistory(user_id=1, book_id=ids[2], format="cbz", visit=1, sequence=1,
                                                 page=17, total=60, finished=False, updated_at=datetime.utcnow()))
        base.session.commit()
        with patch.object(personal.home._Home, "picks", side_effect=AssertionError("Unexpected re-ranking")):
            reply = base.post("shelves", account=1, retain=ids)
        self.assertEqual(reply.status_code, 200)
        self.assertIn("no-store", reply.headers["Cache-Control"])
        self.assertEqual([b["id"] for b in reply.json["shelves"]["suggested"]], ids[2:])
        self.assertEqual(reply.json["shelves"]["suggested"][0]["page"], 17)
        self.assertEqual(reply.json["counts"]["favorite"], 1)
        self.assertNotIn(ids[2], [b["id"] for b in base.payload()["shelves"]["suggested"]])
        self.assertEqual(base.post("shelves", account=1, uid=2, retain=ids).status_code, 409)
        for invalid in (None, [True], [-1], [0], [1, 1], ["1"], list(range(1, 14))):
            self.assertEqual(base.post("shelves", account=1, retain=invalid).status_code, 400)

    def test_history_matches_visible_rows_and_old_tabs_cannot_write(self):
        base = personal.HomeTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        rows = base.payload("/reading-history")["history"]
        self.assertTrue(rows)
        result = base.post("history", account=1)
        self.assertIn("no-store", result.headers["Cache-Control"])
        self.assertEqual(result.json["history"], rows)
        for action in ("history", "shelves", "hide"):
            self.assertEqual(base.post(action, uid=2, account=1, id=1).status_code, 409)
        base.denied.add(1)
        self.assertEqual(base.post("history", account=1).json["history"], [])


@skipUnless(fixture.sync_playwright, "Browser probes need Playwright")
class HomeRestoreTest(TestCase):
    @classmethod
    def setUpClass(cls):
        pw = fixture.sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.site = fixture.HomeDensityTest()
        self.addCleanup(self.site.doCleanups)
        self.site.browser = self.browser
        self.site.setUp()
        self.page = self.site.visit(1440, 900)

    def test_cover_prefetch_and_resize_keep_one_versioned_source_per_tier(self):
        page = self.page
        page.set_viewport_size(dict(width=260, height=844))
        requests = []
        page.on("request", lambda req: requests.append(req.url) if "/cover/1/" in req.url else None)
        page.reload()
        rail = page.locator("[data-kind=reading] .ph-rail")
        first = rail.locator("img").first
        rail.locator("article:first-child img[src*='/sm?']").wait_for()
        page.set_viewport_size(dict(width=1440, height=900))
        rail.locator("article:first-child img[src*='/md?']").wait_for()
        nearby = rail.locator("img[fetchpriority=low]").first
        nearby.wait_for()
        image = nearby.element_handle()
        src = image.get_attribute("src")
        self.assertIn("/md?c=", src)
        image.evaluate("img => img.scrollIntoView({behavior:'instant', inline:'center'})")
        page.wait_for_function("img => img.loading === 'eager' && img.fetchPriority === 'auto'", arg=image)
        self.assertEqual(image.get_attribute("src"), src)
        first.evaluate("img => img.scrollIntoView({behavior:'instant', inline:'start'})")
        data = page.evaluate("JSON.parse(document.querySelector('#ph-state').textContent).payload")
        book = data["shelves"]["reading"][0]
        large = book["cover"]
        medium = large.replace("/lg?", "/md?")
        small = large.replace("/lg?", "/sm?")
        self.assertEqual(first.get_attribute("src"), medium)
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setDeviceMetricsOverride", dict(width=1439, height=900, deviceScaleFactor=2, mobile=False))
        rail.locator("article:first-child img[src*='/lg?']").wait_for()
        cdp.send("Emulation.clearDeviceMetricsOverride")
        update = {key: data[key] for key in ("settings", "shelves", "custom", "counts", "sizes")}
        self.restore("shelves", update)
        self.assertEqual(first.get_attribute("src"), large)
        self.assertEqual(requests, [fixture.SITE + url for url in (small, medium, large)])
        book["cover"] = large.split("?")[0] + "?c=new"
        self.restore("shelves", update)
        self.assertEqual(first.get_attribute("src"), medium.split("?")[0] + "?c=new")

    def test_visible_shelves_before_one_screen_ahead_and_reversal(self):
        page = self.site.visit(390, 844, touch=True)
        page.add_init_script("""
            window.assigned = [];
            const src = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
            Object.defineProperty(HTMLImageElement.prototype, 'src', {...src, set(url) {
                if (url.includes('/cover/')) assigned.push(this);
                src.set.call(this, url);
            }});
        """)
        page.reload()
        rail = page.locator("[data-kind=reading] .ph-rail")
        covers = rail.locator(".ph-cover img")
        visible = page.evaluate("""() => new Promise(resolve => {
            const observer = new IntersectionObserver(entries => {
                observer.disconnect();
                resolve(entries.filter(e => e.intersectionRatio > 0).map(e => assigned.indexOf(e.target)));
            });
            document.querySelectorAll('#ph-content .ph-cover img').forEach(img => observer.observe(img));
        })""")
        self.assertGreater(len(visible), 2)
        self.assertEqual(sorted(visible), list(range(len(visible))))
        rail.locator("article:nth-child(4) img[src]").wait_for()
        self.assertIsNone(covers.nth(4).get_attribute("src"))
        rail.evaluate("""rail => new Promise(done => {
            const move = i => rail.scrollTo({left: rail.children[i].offsetLeft - rail.children[0].offsetLeft,
                                             behavior: 'instant'});
            move(8);
            requestAnimationFrame(() => { move(6); done(); });
        })""")
        rail.locator("article:nth-child(5) img[src]").wait_for()
        self.assertTrue(covers.nth(7).get_attribute("src"))
        self.assertIsNone(covers.nth(10).get_attribute("src"))
        for motion, behavior in (("no-preference", "smooth"), ("reduce", "auto")):
            page.emulate_media(reduced_motion=motion)
            self.assertEqual(rail.evaluate("el => getComputedStyle(el).scrollBehavior"), behavior)

    def test_back_restores_the_book_and_both_axes_after_exposure(self):
        self.site.add_suggestions()
        page = self.site.visit(390, 844, touch=True)
        page.route("**/book/*", lambda route: route.fulfill(content_type="text/html", body="Gallery"))
        rail = page.locator("[data-kind=suggested] .ph-rail")
        rail.evaluate("""el => {
            el.scrollIntoView({block: 'center', behavior: 'instant'});
            el.scrollTo({left: el.scrollWidth, behavior: 'instant'});
        }""")
        book = rail.locator("article").nth(5)
        key = book.get_attribute("data-book")
        before = book.bounding_box()
        page.evaluate("history.replaceState({unrelated:42}, '')")
        book.locator(".ph-cover").tap()
        page.wait_for_url("**/book/" + key)
        covers = []
        page.on("request", lambda req: covers.append(req.url) if "/cover/" in req.url else None)
        page.go_back()
        book.wait_for()
        self.assertIn("/cover/" + key + "/", covers[0])
        self.assertEqual(book.locator("img").evaluate("img => img.fetchPriority"), "high")
        self.assertEqual(page.evaluate("history.state.unrelated"), 42)
        self.assertEqual(book.get_attribute("data-book"), key)
        for axis in ("x", "y"):
            self.assertAlmostEqual(before[axis], book.bounding_box()[axis], delta=2)
        page.locator(".ph-refresh").tap()
        page.wait_for_function("id => !document.querySelector('[data-suggestion=\"' + id + '\"]')", arg=key)

    def test_slow_return_keeps_placeholder_then_shows_neighbor_after_revocation(self):
        self.site.add_suggestions()
        page = self.site.visit(1440, 900)
        page.route("**/book/*", lambda route: route.fulfill(content_type="text/html", body="Gallery"))
        cards = page.locator("[data-suggestion]")
        ids = cards.evaluate_all("items => items.map(item => item.dataset.book)")
        cards.nth(3).locator(".ph-cover").click()
        page.wait_for_url("**/book/" + ids[3])
        self.site.base.denied.add(int(ids[3]))
        pending = []
        covers = []
        page.on("request", lambda req: covers.append(req.url) if "/cover/" in req.url else None)
        page.route("**/ajax/personal-home", lambda route: pending.append(route)
                   if route.request.post_data_json["action"] == "shelves" else route.fallback())
        with page.expect_request(lambda req: req.url.endswith("/ajax/personal-home")
                                 and req.post_data_json["action"] == "shelves"):
            page.go_back(wait_until="commit")
        page.set_viewport_size(dict(width=393, height=852))
        page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        self.assertGreater(page.locator(".ph-loading").bounding_box()["height"], 200)
        self.assertEqual(cards.count(), 0)
        self.assertEqual(covers, [])
        pending[0].fallback()
        neighbor = cards.nth(3)
        neighbor.wait_for()
        self.assertIn("/cover/" + ids[4] + "/", covers[0])
        self.assertEqual(neighbor.get_attribute("data-book"), ids[4])
        self.assertEqual(page.locator(f'[data-book="{ids[3]}"]').count(), 0)
        box = neighbor.bounding_box()
        self.assertTrue(0 <= box["x"] < 393 and 0 <= box["y"] < 852, box)

    def test_added_rail_survives_gallery_and_view_all(self):
        page = self.page
        page.route("**/book/*", lambda route: route.fulfill(content_type="text/html", body="Gallery"))
        page.route("**/newest/stored", lambda route: route.fulfill(content_type="text/html", body="All"))
        shelf = page.locator("[data-kind=added]")
        rail = shelf.locator(".ph-rail")
        rail.evaluate("el => el.scrollTo({left: el.scrollWidth, behavior:'instant'})")
        left = rail.evaluate("el => el.scrollLeft")
        self.assertGreater(left, 0)
        for link in (rail.locator(".ph-cover").last, shelf.locator(".ph-all")):
            with page.expect_navigation():
                link.click()
            page.go_back()
            rail.wait_for()
            self.assertAlmostEqual(rail.evaluate("el => el.scrollLeft"), left, delta=2)

    def test_scroll_during_slow_cover_load_wins_over_saved_position(self):
        page = self.page
        page.locator("[data-kind=added] .ph-cover").first.click()
        page.wait_for_url("**/book/*")
        waiting = []
        page.route("**/cover/**", waiting.append)
        with page.expect_request("**/cover/**"):
            page.go_back(wait_until="commit")
        page.locator(".ph-count").wait_for()
        pane = page.locator(".col-sm-10:has(#personal-home)")
        top = pane.evaluate("p => { p.scrollTop = 120; return p.scrollTop; }")
        self.assertGreater(top, 0)
        page.unroute("**/cover/**", waiting.append)
        for req in waiting:
            req.fallback()
        page.wait_for_load_state()
        self.assertAlmostEqual(pane.evaluate("p => p.scrollTop"), top, delta=1)

    def restore(self, action, payload):
        requests = []

        def sync(route):
            body = route.request.post_data_json
            if body.get("action") != action:
                return route.fallback()
            requests.append(body)
            route.fulfill(json=payload)

        self.page.route("**/ajax/personal-home", sync)
        try:
            with self.page.expect_response(lambda r: r.url.endswith("/ajax/personal-home") and
                                           r.request.post_data_json["action"] == action):
                self.page.evaluate("""() => {
                    document.dispatchEvent(new Event("visibilitychange"));
                    window.dispatchEvent(Object.defineProperty(new Event("pageshow"), "persisted", {value:true}));
                }""")
            self.page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            expected = dict(action=action, account=1)
            if action == "shelves":
                expected["retain"] = [book["id"] for book in payload["shelves"]["suggested"]]
            self.assertEqual(requests, [expected])
        finally:
            self.page.unroute("**/ajax/personal-home", sync)

    def test_unchanged_cards_survive_and_progress_reuses_decoded_image(self):
        page = self.page
        data = page.evaluate("""() => {
            window.cards = Array.from(document.querySelectorAll("#ph-content article"));
            window.lead = cards[0].querySelector("img");
            return JSON.parse(document.querySelector("#ph-state").textContent).payload;
        }""")
        self.assertEqual(page.evaluate("lead.loading"), "eager")
        reading = page.locator("[data-kind=reading] .ph-rail")
        reading.evaluate("el => el.scrollTo({left: 400, behavior:'instant'})")
        left = reading.evaluate("el => el.scrollLeft")
        self.assertGreater(left, 0)
        update = {key: data[key] for key in ("settings", "shelves", "custom", "counts", "sizes")}
        self.restore("shelves", update)
        self.assertTrue(page.evaluate("cards.every(card => card.isConnected)"))
        update["shelves"]["reading"][0]["page"] = 30
        self.restore("shelves", update)
        page.wait_for_function("document.querySelector('.ph-status progress').value === 30")
        self.assertTrue(page.evaluate("lead.isConnected && cards.slice(1).every(card => card.isConnected)"))
        self.assertAlmostEqual(left, reading.evaluate("el => el.scrollLeft"), delta=1)

    def test_history_restores_without_losing_filter(self):
        self.page.goto(fixture.SITE + "/reading-history")
        search = self.page.locator(".ph-filters input")
        search.fill("Invented")
        update = self.page.evaluate("JSON.parse(document.querySelector('#ph-state').textContent).payload.history")
        update = [item for item in update if "Invented" in item["title"]][:1]
        self.assertEqual(len(update), 1)
        self.restore("history", dict(history=update))
        self.page.wait_for_function("document.querySelectorAll('.ph-entry').length === 1")
        self.assertEqual(search.input_value(), "Invented")

    def test_account_change_reloads_but_transient_failure_does_not(self):
        page = self.page
        status = 503

        def respond(route):
            if route.request.post_data_json.get("action") == "shelves":
                return route.fulfill(status=status, json={})
            return route.fallback()

        page.route("**/ajax/personal-home", respond)
        page.evaluate("""() => {
            window.old = document.querySelector("#ph-content article");
            document.dispatchEvent(new Event("visibilitychange"));
        }""")
        page.locator("#ph-toast").wait_for()
        self.assertTrue(page.evaluate("old.isConnected"))
        status = 409
        page.route(fixture.SITE + "/", lambda route: route.fulfill(
            body=self.site.base.client.get("/", headers={"X-Account": "2"}).data,
            content_type="text/html"))
        with page.expect_navigation():
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.assertEqual(page.evaluate("JSON.parse(document.querySelector('#ph-state').textContent).payload.account"), 2)
