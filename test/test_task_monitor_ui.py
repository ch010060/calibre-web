"""Exercise real templates and browser assets against synthetic task responses."""
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from jinja2 import Environment

if __package__:
    from .test_admin_dashboard import SITE, dashboard_page, serve_dashboard, sync_playwright
else:
    from test_admin_dashboard import SITE, dashboard_page, serve_dashboard, sync_playwright


def tasks_page():
    load = Environment.get_template

    def select(env, name, *args, **kwargs):
        return load(env, "tasks.html" if name == "admin.html" else name, *args, **kwargs)

    with patch.object(Environment, "get_template", select):
        return dashboard_page(page="tasks")


def sample():
    steps = [dict(name=name, state=state, duration_ms=ms) for name, state, ms in (
        ("database", "done", 6200), ("search", "done", 1800), ("cache", "done", 18200),
        ("covers", "done", 5000), ("pages", "running", 41000))]
    running = dict(id="daily", kind="DailyMaintenance", source="scheduled", state="running", steps=steps,
                   planned=["database", "search", "cache", "covers", "pages", "retention"],
                   label="pages", progress=64, elapsed_ms=72200, queue_ms=3000, added_at="2026-12-16T04:00:00",
                   started_at="2026-12-16T04:00:03", updated_at="2026-12-16T04:01:15", done=1280,
                   total=2000, unit="books", counts=dict(page=0, pages=204, generated=68, skipped=1500, failed=0))
    queued = dict(id="next", kind="SearchMaintenance", action="scan", state="queued", user="Demo",
                  source="manual", queue_ms=4100, added_at="2026-12-16T04:01:11", cancellable=True)
    history = [dict(queued, id=str(index), state=state, ended_at=f"2026-12-15T20:3{index}:15",
                    elapsed_ms=ms, kind=kind, action=action) for index, (kind, action, state, ms) in enumerate([
                        ("TaskDatabaseMaintenance", "backup", "done", 6800),
                        ("CacheMaintenance", "scan", "done", 13200),
                        ("SearchMaintenance", "scan", "done", 412),
                        ("CacheMaintenance", "pages", "partial", 5400)])]
    activities = [dict(id="activity", kind="TaskRead", message="<b>Example</b>", added_at="2026-12-15T10:00:00")]
    return dict(tasks=[queued, running], history=history, activities=activities, worker_alive=True)


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class TaskMonitorUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def render(self, width, admin=False):
        html = dashboard_page(history=[]) if admin else tasks_page()
        self.payload = sample()
        self.cancelled = []
        self.offline = False
        page = self.browser.new_page(viewport=dict(width=width, height=1080), has_touch=width < 1100)
        self.addCleanup(page.close)
        page.set_default_timeout(4500)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])

        def route(request):
            path = urlsplit(request.request.url).path
            if path == "/tasks.monitor":
                if self.offline:
                    return request.fulfill(status=503)
                if "recent=1" in request.request.url:
                    return request.fulfill(json=dict(self.payload, history=[]))
                return request.fulfill(json=self.payload)
            if path == "/admin.cancel_task":
                self.cancelled.append((request.request.method, request.request.headers.get("x-csrftoken"),
                                       request.request.post_data_json))
                return request.fulfill(status=200)
            if path == "/admin.search_maintenance":
                return request.fulfill(json=dict(running="scan", task_id="next"))
            return serve_dashboard(request, html)

        page.route("**/*", route)
        page.goto(SITE)
        page.locator("#tm-active progress").wait_for()
        return page

    def test_progress_history_cancel_and_responsive_layout(self):
        for width in (1536, 820, 390):
            with self.subTest(width=width):
                page = self.render(width)
                self.assertEqual(page.locator("#tm-active progress").get_attribute("value"), "64")
                self.assertIn("0 / 204", page.locator("#tm-active").inner_text())
                self.assertIn("412 毫秒", page.locator("#tm-recent").inner_text())
                self.assertEqual(page.locator("#tm-recent details").first.get_attribute("data-id"), "3")
                self.assertEqual(page.locator("#tm-active .tm-steps > div").count(), 6)
                for tab in ("tm-current", "tm-history", "tm-activity"):
                    page.locator('[aria-controls="' + tab + '"]').click()
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertTrue(page.locator("#task-monitor").evaluate("n => n.scrollWidth <= n.clientWidth"))
                self.assertEqual(page.locator(".tm-bars span").count(), 3)
                self.assertIn("<b>Example</b>", page.locator("#tm-activity").inner_text())
                page.locator('[aria-controls="tm-current"]').click()
                page.locator("#tm-queue button").click()
                page.keyboard.press("Escape")
                self.assertFalse(self.cancelled)
                page.locator("#tm-queue button").click()
                page.locator("dialog .tm-cancel").click()
                page.locator("#tm-feedback").wait_for()
                self.assertEqual(self.cancelled, [("POST", "csrf", {"task_id": "next"})])

    def test_active_poll_keeps_history_and_refreshes_activities(self):
        page = self.render(1024)
        self.payload["activities"][0]["message"] = "Next event"
        self.payload["tasks"].append(dict(self.payload["history"][0], ended_at="2026-12-16T04:01:19",
                                          id="extra", elapsed_ms=216))
        page.locator("#tm-recent").get_by_text("216 毫秒").wait_for()
        self.assertEqual(page.locator("#tm-recent details").count(), 5)
        self.assertEqual(page.locator("#tm-list details").count(), 4)
        self.assertIn("Next event", page.locator("#tm-activity").text_content())

    def test_vector_repair_shows_progress_and_verified_count(self):
        page = self.render(820)
        self.payload["tasks"][1].update(kind="SearchMaintenance", action="repair", label="verify_vectors",
                                        done=2, total=3, unit="documents", counts=dict(repaired=2),
                                        planned=[], steps=[])
        active = page.locator("#tm-active")
        active.get_by_text("驗證 AI 向量", exact=True).wait_for()
        for value in ("補齊 AI 向量", "2 / 3", "已補齊向量 2"):
            self.assertIn(value, active.inner_text())

    def test_alias_sync_progress_and_counts(self):
        page = self.render(820)
        self.payload["tasks"][1].update(kind="SearchMaintenance", action="sync", label="sync_aliases",
                                        done=None, total=None, unit=None, planned=[], steps=[],
                                        counts=dict(aliases_changed=0, aliases_updated=4))
        active = page.locator("#tm-active")
        active.get_by_text("同步跨語別名", exact=True).wait_for()
        for value in ("待同步別名 0", "已更新別名 4"):
            self.assertIn(value, active.inner_text())

    def test_daily_coverage_progress_and_history(self):
        page = self.render(820)
        daily = self.payload["tasks"][1]
        daily["planned"].insert(-1, "coverage")
        daily["steps"][-1]["state"] = "done"
        daily["steps"].append(dict(name="coverage", state="running"))
        daily.update(label="scan_pages", progress=50, done=2, total=4, counts=dict(pages=128, missing=3, failed=0))
        active = page.locator("#tm-active")
        active.get_by_text("檢查內頁縮圖", exact=True).wait_for()
        self.assertEqual(active.locator("progress").get_attribute("value"), "50")
        for value in ("縮圖驗證", "2 / 4 本", "頁數 128", "缺少 3", "尚未開始"):
            self.assertIn(value, active.inner_text())

        counts = dict(covers=12, missing_covers=0, pages=256, missing_pages=3, bad_sources=1, bad_archives=2)
        history = self.payload["history"]
        for index, state in enumerate(("done", "partial", "skipped", "failed")):
            step = dict(name="coverage", state=state, duration_ms=1450)
            if state == "partial":
                step["counts"] = counts
            if state == "done":
                step["counts"] = dict(counts, missing_pages=0, bad_sources=0, bad_archives=0)
            history[index].update(kind="DailyMaintenance", state=state, steps=[step])
        history[3]["steps"][0]["counts"] = dict(pages=128, missing=3, failed=0)
        history[1]["error"] = "coverage/missing, coverage/source"
        history[3]["error"] = "coverage/changed, coverage/failed"
        page.locator('[aria-controls="tm-history"]').click()
        listing = page.locator("#tm-list")
        listing.get_by_text("縮圖驗證", exact=True).first.wait_for(state="attached")
        for index, state in enumerate(("已完成", "部分失敗", "已略過", "失敗")):
            row = listing.locator(f'details[data-id="{index}"]')
            row.locator("summary").click()
            self.assertIn(state, row.locator(".tm-steps").inner_text())
            if index == 0:
                self.assertIn("內頁 256 / 256，缺少 0", row.inner_text())
            elif index == 1:
                for value in ("封面 12 / 12，缺少 0", "內頁 253 / 256，缺少 3",
                              "原始封面異常 1", "漫畫檔案異常 2", "仍有縮圖缺漏", "縮圖來源異常"):
                    self.assertIn(value, row.inner_text())
            elif index == 2:
                self.assertNotIn("缺少", row.inner_text())
            else:
                self.assertIn("頁數 128", row.inner_text())
                self.assertNotIn("內頁 128 /", row.inner_text())
                self.assertIn("驗證期間書庫已變動", row.inner_text())
                self.assertIn("縮圖驗證失敗", row.inner_text())
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_task_history_translates_alias_errors_and_preserves_unrelated_codes(self):
        page = self.render(820)
        self.payload["history"][2].update(state="failed", error="search/alias_pending")
        self.payload["history"][3].update(kind="DailyMaintenance", error="search/alias_offline, pages/failed")
        page.locator('[aria-controls="tm-history"]').click()
        listing = page.locator("#tm-list")
        listing.get_by_text("尚待確認", exact=False).first.wait_for(state="attached")
        for value in ("下次同步再試", "pages/failed"):
            self.assertIn(value, listing.text_content())

    def test_retained_percent_for_failed_and_stopped_conversions(self):
        page = self.render(820)
        for index, state in enumerate(("failed", "stopped")):
            self.payload["history"][index].update(kind="TaskConvert", state=state, progress=37 + index,
                                                   unit="percent")
        page.locator('[aria-controls="tm-history"]').click()
        for index in range(2):
            row = page.locator(f'#tm-list details[data-id="{index}"]')
            row.locator("summary").click()
            row.get_by_text(f"最後進度 {37 + index}%").wait_for()
            self.assertIn(f"最後進度 {37 + index}%", page.locator("#tm-recent").text_content())

    def test_indeterminate_connection_loss_and_recovery(self):
        page = self.render(820)
        self.payload["tasks"][1].update(progress=None, total=None, label="inventory")
        page.locator("progress:not([value])").wait_for()
        self.offline = True
        page.locator(".tm-alert:not(:empty)").wait_for()
        self.assertIn("盤點快取", page.locator("#tm-active").inner_text())
        self.offline = False
        self.payload.update(tasks=[], worker_alive=False)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.locator(".tm-empty").wait_for()
        self.assertIn("背景服務", page.locator(".tm-alert").inner_text())

    def test_admin_live_schedule_and_queued_manual_task(self):
        page = self.render(1024, admin=True)
        self.payload["daily"] = [dict(time="2026-12-16 04:00:00", errors=[], duration=0.41, running=True,
                                      steps=[dict(name="database", start=0, duration=0.41)])]
        page.locator("#ad-gantt .ad-step").wait_for()
        self.assertIn("410 毫秒", page.locator("#ad-gantt").inner_text())
        self.assertEqual(page.locator(".ad-days i").count(), 30)
        self.assertIn("排隊中", page.locator("[data-kind=search] [data-status]").text_content())
        self.assertIn("排隊中", page.locator('[data-check="search"]').text_content())
        self.assertEqual(page.locator("#tm-preview button").count(), 0)
