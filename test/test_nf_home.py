"""Restored home pages revalidate in place, including the current account."""
from unittest import TestCase, skipUnless

if __package__:
    from . import test_home_density as fixture, test_personal_home as personal
else:
    import test_home_density as fixture
    import test_personal_home as personal


class HomeRefreshTest(TestCase):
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
            self.assertEqual(requests, [dict(action=action, account=1)])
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
