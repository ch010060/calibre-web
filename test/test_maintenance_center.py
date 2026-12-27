"""Browser checks for the opt-in maintenance panel, with no server or real jobs."""
import unittest
from urllib.parse import urlsplit

if __package__:
    from . import test_admin_dashboard as dashboard
else:
    import test_admin_dashboard as dashboard


@unittest.skipUnless(dashboard.sync_playwright, "Playwright required")
class MaintenanceCenterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = dashboard.sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome")
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        html = dashboard.dashboard_page()
        self.posts, self.loads, errors = [], [], []
        self.data = dict(maintenance=dict(daily=[], tags=[], retry=[]),
                         schedule=dict(daily="unverified", tags="unverified"),
                         controls=dict(enabled=True, hour=4, duration=30, retryable=[], version="v1"))
        self.page = page = self.browser.new_page(viewport=dict(width=1440, height=960))
        self.addCleanup(page.close)
        self.addCleanup(self.assertEqual, errors, [])
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(4000)

        def serve(route):
            request = route.request
            url = urlsplit(request.url)
            if url.path == "/tasks.monitor" and "maintenance=1" in url.query:
                self.loads.append(request.url)
                return route.fulfill(json=self.data)
            if request.method == "POST":
                self.posts.append((request.headers.get("x-csrftoken"), url.path, request.post_data_json))
                return route.fulfill(status=self.status, json={})
            dashboard.serve_dashboard(route, html, {"/tasks.monitor": dict(
                tasks=[], activities=[], history=[], daily=[], worker_alive=True)})

        self.status = 200
        page.route("**/*", serve)
        page.goto(dashboard.SITE)
        self.assertFalse(self.loads)
        self.panel = page.locator("#daily-center")

    def open_panel(self):
        self.page.locator('.ad-nav [href="#daily"]').click()
        self.panel.locator("#dc-stages tr").first.wait_for()

    def test_legacy_fallback_and_narrow_layout(self):
        self.open_panel()
        self.assertEqual(len(self.loads), 1)
        self.assertIn("起訖未記錄", self.panel.inner_text())
        self.panel.locator("#dc-dense").click()
        self.panel.locator('[data-range="30"]').click()
        self.assertEqual(self.panel.locator('[data-range="30"]').get_attribute("aria-pressed"), "true")
        for width in [1366, 1024, 390, 320]:
            self.page.set_viewport_size(dict(width=width, height=844))
            self.assertTrue(self.panel.evaluate("n => n.scrollWidth <= n.clientWidth"))
        self.assertFalse(self.posts)

    def test_targeted_retry_requires_confirmation_and_refreshes_stale_state(self):
        self.data["controls"]["retryable"] = [dict(attempt="abc", phase="creator_banners")]
        self.status = 409
        self.open_panel()
        button = self.panel.locator("[data-retry]")
        button.click()
        self.page.keyboard.press("Escape")
        self.assertFalse(self.posts)
        button.click()
        self.panel.locator("#dc-confirm").click()
        self.panel.locator("#dc-notice").get_by_text("已變更", exact=False).wait_for()
        self.assertEqual(self.posts, [("csrf", "/admin.maintenance_controls",
                                       dict(action="retry", phase="creator_banners", attempt="abc"))])

    def test_pause_is_scoped_and_versioned(self):
        self.open_panel()
        self.panel.locator("#dc-minutes").select_option("60")
        self.panel.locator("#dc-pause").click()
        self.panel.locator("#dc-confirm").click()
        self.panel.locator("#dc-notice").get_by_text("已暫停", exact=False).wait_for()
        self.assertEqual(self.posts, [("csrf", "/admin.maintenance_controls",
                                       dict(action="pause", minutes=60, version="v1"))])

    def test_journal_replaces_rollup_and_keeps_recovery_separate(self):
        start = "2026-12-27T04:00:00+08:00"
        phase = "creator_discovery"
        self.data["daily"] = [dict(attempt="a", time="2026-12-27 04:00:01", errors=[], steps=[])]
        self.data["schedule"].update(daily="partial", tags="deferred")
        self.data["maintenance"].update(
            daily=[dict(id="a", job="daily", started=start, duration=30, counts=dict(covers=0, pages=1, repaired=0),
                        state="partial", steps=[dict(name=phase, state="failed", duration=30,
                                                    parts=dict(discovery=dict(state="failed", duration=20),
                                                               sources=dict(state="ok", duration=8, counts=dict(identity=2))))])],
            retry=[dict(id="b", job="retry", parent="a", started="2026-12-27T04:14:03+08:00", phase=phase,
                        state="unchanged", steps=[dict(name=phase, state="unchanged", duration=2)], counts={})],
            tags=[dict(id="c", job="tags", started="2026-12-27T05:30:00+08:00", counts=dict(inferred=0),
                       state="deferred", reason="reading", steps=[])])
        self.open_panel()
        self.assertEqual(self.panel.locator("#dc-run option").count(), 4)
        self.assertEqual(self.panel.locator("#dc-images").inner_text(), "1 張")
        self.assertEqual(self.panel.locator("#dc-daily").inner_text(), "部分異常")
        self.assertIn("重試 · 無異動", self.panel.locator("#dc-stages").inner_text())
        self.assertEqual(self.panel.locator("[data-retry]").count(), 0)
        self.panel.locator("#dc-events summary").click()
        self.assertIn("探索與 OCR", self.panel.inner_text())
        self.assertIn("身分待核對 2", self.panel.inner_text())
        self.assertIn("閱讀中", self.panel.inner_text())
        self.panel.locator("#dc-run").select_option(index=2)
        self.assertIn("04:14:03", self.panel.locator("#dc-stages").text_content())
        self.assertFalse(self.posts)

    def test_pause_blocks_retries_and_resume_uses_current_version(self):
        self.data["controls"].update(blocked=True, paused_until="2026-12-27T08:20:00+08:00", version="v2",
                                     retryable=[dict(attempt="r1", phase="pages")])
        self.open_panel()
        self.assertTrue(self.panel.locator("[data-retry]").is_disabled())
        self.assertIn("08:20", self.panel.locator("#dc-pressure").inner_text())
        self.panel.locator("#dc-pause").click()
        self.panel.locator("#dc-confirm").click()
        self.panel.get_by_text("已恢復背景作業", exact=True).wait_for()
        self.assertEqual(self.posts, [("csrf", "/admin.maintenance_controls", dict(action="resume", version="v2"))])
