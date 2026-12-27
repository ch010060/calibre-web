"""Render the complete admin layout without importing cps or connecting to a library."""
import unittest
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


def dashboard_page(locale="zh_Hant_TW", template="admin.html", **overrides):
    def url_for(endpoint, **kwargs):
        return "/static/" + kwargs["filename"] if endpoint == "static" else "/" + endpoint

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters.update(shortentitle=lambda value, length: value[:length], last_modified=str,
                       get_cover_srcset=str, get_series_srcset=str, cache_timestamp=str)
    env.globals.update(url_for=url_for, _=str, csrf_token=lambda: "csrf", get_flashed_messages=lambda **kw: [])
    user = dict(id=1, name="Demo", locale=locale, is_authenticated=True, is_anonymous=False,
                view_settings={}, role_admin=lambda: True, role_upload=lambda: False,
                role_anonymous=lambda: False, role_edit_shelfs=lambda: True, role_edit=lambda: True,
                role_passwd=lambda: False, role_download=lambda: True, role_delete_books=lambda: False,
                role_viewer=lambda: True, downloads=dict(count=lambda: 0), email="demo@example.org")
    config = dict(schedule_auto_maintenance=True, schedule_start_time=4, schedule_duration=30,
                  config_meilisearch_enabled=True, config_meilisearch_host="demo", schedule_meilisearch_sync=True,
                  ai_search_enabled=True,
                  config_calibre_dir="/library", config_port=8083, config_books_per_page=60,
                  get_mail_server_configured=lambda: False, get_log_level=lambda: "INFO",
                  config_content_thumbs_enabled=True, schedule_generate_book_covers=True)
    names = ["自然", "旅行", "天文", "建築", "海洋", "攝影", "植物", "音樂", "藝術", "設計"]
    metrics = dict(books=2000, authors=400, publishers=150, tags=64, group_by="category",
                   categories=[("文學", 1000), ("科普", 600), ("雜誌", 300), ("圖鑑", 100)],
                   top_tags=list(zip(names, [1210, 980, 670, 532, 417, 320, 205, 180, 90, 65])))
    today = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    steps = [dict(name=name, start=start, duration=duration) for name, start, duration in (
        ("database", 0, 50), ("search", 50, 80), ("cache", 130, 150), ("covers", 280, 40),
        ("pages", 320, 255), ("retention", 575, 25))]
    history = [dict(time=(today - timedelta(days=i)).strftime("%Y-%m-%d 04:00:00"),
                    duration=600 + i % 4 * 55, steps=steps, errors=[], rows=0, files=1, backup="sample",
                    unknown=0, index=0, uploaded=5, covers=1, pages=6, retired=0, library=2000,
                    vector_status="ok", vector_missing=0, embedded=2000, repaired=0) for i in range(29, -1, -1)]
    context = dict(instance="Calibre-Web", title="Admin", page="admin", allUser=[user], config=config,
                   g=dict(user=user, current_theme=1, meilisearch_enabled=True, shelves_access=[]),
                   feature_support=dict(scheduler=True, updater=True), request=dict(args={}),
                   schedule_time="04:00", schedule_duration="30 min", server_time=today, metrics=metrics,
                   history=history, commit="demo")
    context.update(overrides)
    context["daily_report"] = context["history"][-1] if context["history"] else None
    return env.get_template(template).render(**context)


def serve_dashboard(route, html, responses=None):
    path = urlsplit(route.request.url).path
    if responses and path in responses:
        return route.fulfill(json=responses[path])
    if path == "/admin.service_health":
        return route.fulfill(json=service_sample())
    if path == "/admin.snapshots_api":
        now = datetime.now().astimezone().replace(hour=4, minute=0, second=0)
        rows = [dict(id=f"sample{i}", created=(now - timedelta(days=i)).isoformat(), kind="daily",
                     pinned=False, bytes=30000000, books=2000, protected=False, expires=False, valid=True)
                for i in range(7)]
        return route.fulfill(json=dict(snapshots=rows, automatic=True, last=None))
    if path == "/admin.database_maintenance":
        return route.fulfill(json=dict(backups=7, latest="sample0"))
    if path in ("/admin.thumbnail_maintenance", "/admin.search_maintenance"):
        return route.fulfill(json=dict(running=None, last=None))
    return serve_library(route, html)


def service_sample():
    return dict(checked_at=datetime.now().astimezone().isoformat(), stale=False, pending=False,
                services=dict(app="ok", https="ok", meili="ok", ollama="idle", worker="ok"),
                tls=dict(days=84, expires_at="2027-03-16T00:00:00+00:00", renewal="ok", renewal_at=None),
                disks=[dict(kind="app", name="System", state="ok", total=100 * 1024**3, free=40 * 1024**3,
                            used_pct=60)])


class DashboardTemplateTest(unittest.TestCase):
    def test_empty_library_and_no_report_still_render_all_admin_tools(self):
        empty = dict(books=0, authors=0, publishers=0, tags=0, top_tags=[], categories=[], group_by="series")
        for metrics in (None, empty):
            with self.subTest(metrics=metrics):
                html = dashboard_page(metrics=metrics, history=[])
                self.assertNotIn('id="ad-tags-toggle"', html)
                for name in ("snapshot-open", "admin_new_user", "admin_edit_scheduled_tasks", "admin_restart"):
                    self.assertIn(f'id="{name}"', html)


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class AdminDashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def dashboard(self, width, responses=None, cache_requests=None, **kwargs):
        html = dashboard_page(**kwargs)
        page = self.browser.new_page(viewport=dict(width=width, height=1080), has_touch=width < 1100)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        def check_requests(req):
            if req.method == "GET":
                return
            if cache_requests is not None and req.method == "POST" and urlsplit(req.url).path == "/admin.search_cache_action":
                cache_requests.append((req.headers.get("x-csrftoken"), req.post_data_json))
            else:
                errors.append(req.url)

        page.on("request", check_requests)
        self.addCleanup(self.assertEqual, errors, [])
        page.route("**/*", lambda route: serve_dashboard(route, html, responses))
        page.goto(SITE)
        return page

    def check_width(self, page):
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.assertTrue(page.locator("#admin-dashboard").evaluate("node => node.scrollWidth <= node.clientWidth"))

    def test_standby_and_degraded_services_are_separate_from_scheduled_health(self):
        sample = service_sample()
        sample["services"]["ollama"] = "error"
        page = self.dashboard(402, responses={"/admin.service_health": sample})
        page.locator('#admin-dashboard[data-problem="search"]').wait_for()
        self.assertIn("Ollama", page.locator("#ad-health").inner_text())
        self.assertIn("無法連線", page.locator("#ad-event-list").inner_text())
        self.assertEqual(page.locator('[data-check=auto]').get_attribute("data-state"), "ok")
        self.assertIn("84", page.locator("#ad-tls").inner_text())
        self.check_width(page)
        sample["services"]["ollama"] = "idle"
        page.locator('nav.ad-nav a[href="#maintenance"]').click()
        page.locator('nav.ad-nav a[href="#overview"]').click()
        page.locator('#ad-health[data-state="ok"]').wait_for()
        self.assertIn("模型待命", page.locator(".ad-live").inner_text())
        self.assertIn("Ollama已恢復", page.locator("#ad-event-list").inner_text())

    def test_stale_probe_missing_drive_and_renewal_failure(self):
        sample = service_sample()
        sample.update(stale=True, disks=[dict(kind="library", state="missing", name="")])
        sample["tls"]["renewal"] = "error"
        page = self.dashboard(1024, responses={"/admin.service_health": sample})
        page.locator('#ad-health[data-state="error"]').wait_for()
        self.assertIn("資料逾期", page.locator(".ad-live").inner_text())
        self.assertEqual(page.locator("#ad-disks meter").count(), 0)
        self.assertIn("檢查失敗", page.locator("#ad-health").inner_text())
        self.assertIn("磁碟", page.locator("#ad-disks").inner_text())

    def test_daily_trends_and_backup_evidence(self):
        history = [dict(time=(datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d 04:00:00"),
                        duration=20 if i else 100, steps=[dict(name="database", duration=1, start=0)],
                        backup=None, rows=0, repaired=1, covers=0 if i else 7323, library=2000,
                        catalog_changes=dict(status="ok", since="2026-12-19", added=4, removed=2,
                                             languages=3, tags=1, sources=5), errors=[])
                   for i in range(3, -1, -1)]
        history[-1].update(backup_status="verified_unchanged", backup_verified_at=history[-1]["time"])
        history[-1]["disk_free"] = dict(library=42 * 1024 ** 3)
        for i, run in enumerate(history):
            run["steps"].append(dict(name="pages", duration=71 if i == 3 else 17, start=1))
        history[-1].update(creator_pixiv=dict(cooldown=35), phase_states=dict(creator_pixiv="cooldown"))
        history[-1]["steps"].append(dict(name="creator_pixiv", duration=1, start=72))
        page = self.dashboard(390, history=history)
        page.locator('#ad-health[data-state="warn"]').wait_for()
        self.assertIn("連續三次修復向量", page.locator("#ad-health").inner_text())
        self.assertIn("7,323", page.locator("#ad-peak").inner_text())
        self.assertIn("內頁補齊偏慢", page.locator("#ad-peak").inner_text())
        self.assertNotIn("[object Object]", page.locator("#ad-log").text_content())
        self.assertIn("連續 4 天無變更", page.locator("#ad-verification").inner_text())
        self.assertIn("完整驗證", page.locator("#ad-verification").inner_text())
        heights = page.locator(".ad-stack").evaluate_all("nodes => nodes.map(n => n.offsetHeight)")
        self.assertGreater(heights[-1], 90)
        self.assertAlmostEqual(heights[-2] / heights[-1], .2, delta=.02)
        page.select_option("#ad-metric", "library")
        self.assertIn("—", page.locator("#ad-week-chart button").nth(-2).inner_text())
        self.assertIn("最高 42 ·", page.locator("#ad-peak").inner_text())
        page.select_option("#ad-metric", "languages")
        self.assertIn("3", page.locator("#ad-week-chart button").last.inner_text())
        page.locator("#ad-week-chart button").last.tap()
        self.assertIn("格式、檔名或大小 5", page.locator("#ad-log details[open]").inner_text())
        page.keyboard.press("Escape")
        self.check_width(page)

    def test_failed_backup_cannot_be_unchanged_or_verified(self):
        run = dict(time=datetime.now().strftime("%Y-%m-%d 04:00:00"), duration=1, backup_status="failed",
                   steps=[dict(name="database", duration=1, start=0)], errors=["database/failed"])
        page = self.dashboard(402, history=[run])
        page.locator('#admin-dashboard[data-problem="schedule"]').wait_for()
        self.assertIn("備份失敗", page.locator("#ad-verification").inner_text())
        self.assertNotIn("無變更", page.locator("#ad-verification").inner_text())
        self.assertLess(page.locator(".ad-timeline").bounding_box()["y"], page.locator(".ad-live").bounding_box()["y"])


    def test_cache_stats_actions_and_warmup_failure(self):
        info = dict(enabled=True, warm_status="never", warm_at=None, avg_ms=12.5, hits=2, misses=6,
                    size=6, capacity=256, vector_hits=3, vector_misses=2, vector_size=2, vector_capacity=256)
        monitor = dict(tasks=[], activities=[], history=[], worker_alive=True, search_cache=info)
        requests = []
        responses = {"/tasks.monitor": monitor, "/admin.search_cache_action": dict(info, warm_status="running")}
        page = self.dashboard(820, responses=responses, cache_requests=requests)
        card = page.locator("#ad-search-cache")
        card.get_by_text("12.5 ms").wait_for()
        self.assertIn("25.0%", card.locator('[data-usage="candidate"]').inner_text())
        self.assertIn("60.0%", card.locator('[data-usage="vector"]').inner_text())
        self.assertEqual(card.locator("meter").first.evaluate("el => [el.value, el.max]"), [6, 256])
        self.check_width(page)
        warm = card.locator('[data-action="warm"]')
        warm.click()
        card.get_by_text("預熱中").wait_for()
        self.assertTrue(warm.is_disabled())
        monitor["search_cache"] = dict(info, warm_status="failed", warm_at=1700000000)
        page.evaluate("""data => document.querySelector("#admin-dashboard").dispatchEvent(
            new CustomEvent("monitor-update", {detail: data}))""", monitor)
        self.assertIn("預熱失敗", card.inner_text())
        self.assertTrue(warm.is_enabled())
        page.set_viewport_size(dict(width=390, height=844))
        self.check_width(page)
        responses["/admin.search_cache_action"] = dict(info, hits=0, misses=0, size=0, vector_hits=0,
                                                       vector_misses=0, vector_size=0, avg_ms=None)
        clear = card.locator('[data-action="clear"]')
        clear.click()
        card.get_by_text("已清除快取與統計").wait_for()
        self.assertTrue(clear.is_disabled())
        self.assertEqual(card.get_by_text("尚無查詢").count(), 2)
        self.assertEqual(requests, [("csrf", {"action": "warm"}), ("csrf", {"action": "clear"})])

    def test_responsive_overview_and_navigation(self):
        for width, locale in ((1536, "zh_Hant_TW"), (1024, "zh_Hant_TW"), (820, "zh_Hant_TW"), (390, "en")):
            with self.subTest(width=width, locale=locale):
                page = self.dashboard(width, locale=locale)
                page.locator('#ad-health[data-state="ok"]').wait_for()
                self.assertEqual(page.locator(".ad-days i").count(), 30)
                self.assertEqual(page.locator(".ad-step").count(), 6)
                self.assertEqual(page.locator(".ad-tag:visible").count(), 6)
                self.check_width(page)
                page.locator("#ad-tags-toggle").click()
                self.assertEqual(page.locator(".ad-tag:visible").count(), 10)
                self.assertEqual(page.locator(".ad-tag:visible b").last.inner_text(), "65")
                self.check_width(page)
                page.locator("[data-show-runs]").first.click()
                page.locator("#ad-runs[open]").wait_for()
                self.assertEqual(page.locator("#ad-log details").count(), 30)
                self.assertEqual(page.locator("#ad-trend .ad-bars i").count(), 30)
                page.keyboard.press("Escape")
                for tab, control in (("maintenance", "#library-maintenance"), ("accounts", "#admin_new_user"),
                                     ("settings", "#admin_edit_scheduled_tasks"), ("tools", "#admin_restart"),
                                     ("backups", "#snapshot-open"), ("overview", "#ad-health")):
                    page.locator(f'#admin-dashboard [href="#{tab}"]').first.click()
                    page.locator(control).wait_for()
                    self.assertEqual(page.locator("[data-panel]:visible").count(), 1)
                    self.check_width(page)
                page.locator("[data-open-backups]").first.click()
                page.locator("#snapshot-history tbody tr").first.wait_for()
                page.keyboard.press("Escape")

    def test_recent_scans_show_coverage_and_pending_changes_without_running_tasks(self):
        stamp = datetime.now().replace(hour=11).astimezone().isoformat()
        search = dict(action="scan", time=stamp, library=2000, missing=2, changed=0, stale=1)
        cache = dict(action="scan", time=stamp, covers=500, missing_covers=0, pages=3000, missing_pages=30)
        page = self.dashboard(1024, responses={"/admin.search_maintenance": dict(last=search),
                                              "/admin.thumbnail_maintenance": dict(last=cache)})
        page.locator('#ad-health[data-state="warn"]').wait_for()
        self.assertIn("3", page.locator('[data-check="search"]').inner_text())
        page.locator('.ad-nav [href="#maintenance"]').click()
        for key, percentage in (("search", "99.9%"), ("covers", "100%"), ("pages", "99%")):
            self.assertEqual(page.locator(f'[data-meter="{key}"] b').inner_text(), percentage)

    def test_vector_gap_is_independent_of_catalog_coverage(self):
        scan = dict(action="scan", time=datetime.now().replace(hour=11).astimezone().isoformat(),
                    library=2000, indexed=2000, missing=0, changed=0, stale=0, unknown=0, embedded=1997,
                    vector_status="missing", vector_missing=3, vector_repairable=3)
        page = self.dashboard(820, responses={"/admin.search_maintenance": dict(last=scan, token="preview", expires=60)})
        page.locator('[data-check="vectors"][data-state="warn"]').wait_for()
        self.assertEqual(page.locator('[data-check="search"]').get_attribute("data-state"), "ok")
        self.assertIn("AI 向量 · 缺少 3", page.locator("#ad-health").inner_text())
        page.locator('.ad-nav [href="#maintenance"]').click()
        self.assertEqual(page.locator('[data-meter="search"] b').inner_text(), "100%")
        self.assertEqual(page.locator('[data-meter="vectors"] b').inner_text(), "99.85%")
        self.assertTrue(page.locator('[data-job="repair"]').is_enabled())
        self.check_width(page)

    def test_no_repair_for_disabled_unavailable_changed_or_unverified_vectors(self):
        for status, missing, control in (("disabled", None, "未啟用"), ("unavailable", None, "無法讀取"),
                                         ("missing", 1, "缺少 1"), ("ok", 0, "檢查完成")):
            with self.subTest(status=status):
                scan = dict(action="scan", time=datetime.now().replace(hour=11).astimezone().isoformat(),
                            library=100, indexed=101, missing=0, changed=1, stale=0, unknown=1, embedded=100 - (missing or 0),
                            vector_status=status, vector_missing=missing, vector_repairable=0)
                page = self.dashboard(390, responses={"/admin.search_maintenance": dict(last=scan, token="sample", expires=60)})
                page.locator('[data-check="search"][data-state="warn"]').wait_for()
                self.assertEqual(page.locator('[data-check="vectors"]').inner_text(), control)
                page.locator('.ad-nav [href="#maintenance"]').click()
                self.assertTrue(page.locator('[data-job="repair"]').is_disabled())
                meter = page.locator('[data-meter="vectors"]')
                if missing is None:
                    self.assertEqual(meter.locator("b").inner_text(), "—")
                else:
                    self.assertIn(" / 100 ", meter.locator("small").inner_text())
                self.check_width(page)

    def test_daily_vector_gap_supersedes_older_success(self):
        today = datetime.now().strftime("%Y-%m-%d 04:00:00")
        run = dict(time=today, duration=10, errors=["search/vectors"], steps=[dict(name="search", start=0, duration=10)],
                   library=100, index=0, uploaded=1, vector_status="missing", vector_missing=1, repaired=2, embedded=99)
        old = dict(action="scan", time=(datetime.now().astimezone() - timedelta(days=1)).isoformat(),
                   library=100, vector_status="ok", vector_missing=0, embedded=100)
        page = self.dashboard(1024, history=[run], responses={"/admin.search_maintenance": dict(last=old)})
        page.locator('[data-kind="search"] [data-job="scan"]:enabled').wait_for(state="attached")
        self.assertIn("缺少 1", page.locator('[data-check="vectors"]').inner_text())
        self.assertEqual(page.locator('[data-check="search"]').get_attribute("data-state"), "ok")
        self.assertEqual(page.locator('[data-meter="vectors"] b').text_content(), "99%")
        self.assertIn("補齊向量 2", page.locator("#ad-log").text_content())

    def test_alias_only_preview_keeps_catalog_coverage_and_daily_counts(self):
        run = dict(time=datetime.now().strftime("%Y-%m-%d 04:00:00"), duration=10, errors=[], rows=0, unknown=0,
                   steps=[dict(name="search", start=0, duration=10)], uploaded=0, index=0, library=20,
                   aliases_changed=0, aliases_updated=4)
        scan = dict(action="scan", time=datetime.now().replace(hour=11).astimezone().isoformat(),
                    library=20, indexed=20, missing=0, changed=0, stale=0, unknown=0, vector_status="disabled",
                    aliases_changed=2, aliases_updated=0)
        page = self.dashboard(820, history=[run], responses={
            "/admin.search_maintenance": dict(last=scan, token="preview", expires=60)})
        page.locator('[data-check="search"][data-state="warn"]').wait_for()
        self.assertIn("待同步別名 2", page.locator("#ad-health").inner_text())
        self.assertIn("已更新別名 4", page.locator("#ad-log").text_content())
        page.locator('.ad-nav [href="#maintenance"]').click()
        self.assertIn("已更新別名 4", page.locator("#library-maintenance").inner_text())
        self.assertEqual(page.locator('[data-meter="search"] b').inner_text(), "100%")
        page.locator('[data-job="sync"]').click()
        self.assertIn("同步跨語別名 2 筆", page.locator("#library-maintenance [data-impact]").inner_text())
        self.assertTrue(page.locator('[data-job="repair"]').is_disabled())

    def test_alias_errors_localized_in_daily_and_manual_status(self):
        for reason, locale, message in (("alias_offline", "zh_Hant_TW", "下次同步再試"),
                                        ("alias_pending", "zh_Hant_TW", "尚待確認"),
                                        ("alias_verify", "en", "verification failed")):
            with self.subTest(reason=reason):
                run = dict(time=datetime.now().strftime("%Y-%m-%d 04:00:00"), duration=4,
                           errors=["search/" + reason], steps=[dict(name="search", start=0, duration=4)])
                last = dict(time=datetime.now().replace(hour=11).astimezone().isoformat(), action="sync", error=reason)
                page = self.dashboard(820, locale=locale, history=[run],
                                      responses={"/admin.search_maintenance": dict(last=last)})
                page.locator('[data-kind="search"] [data-job="scan"]:enabled').wait_for(state="attached")
                for selector in ("#ad-health", "#ad-log", "#library-maintenance > p", '[data-kind="search"] [data-status]'):
                    self.assertIn(message, page.locator(selector).text_content())
                self.assertEqual(page.locator('[data-meter="search"] b').text_content(), "—")
                self.assertTrue(page.locator('[data-job="sync"]').is_disabled())
                self.check_width(page)

    def test_pending_alias_recovery_without_catalog_or_alias_changes(self):
        scan = dict(action="scan", time=datetime.now().replace(hour=11).astimezone().isoformat(),
                    library=20, indexed=20, missing=0, changed=0, stale=0, unknown=0, vector_status="disabled",
                    aliases_changed=0, aliases_updated=0, aliases_recoverable=1)
        page = self.dashboard(820, responses={"/admin.search_maintenance": dict(last=scan, token="token", expires=60)})
        page.locator('[data-check="search"][data-state="warn"]').wait_for()
        self.assertIn("待完成別名核對", page.locator("#ad-health").inner_text())
        page.locator('.ad-nav [href="#maintenance"]').click()
        self.assertIn("待完成別名核對", page.locator('[data-kind="search"] [data-status]').inner_text())
        page.locator('[data-job="sync"]').click()
        self.assertIn("核對", page.locator("#library-maintenance [data-impact]").inner_text())

    def test_newer_daily_run_supersedes_previous_manual_error(self):
        last = dict(time=(datetime.now().astimezone() - timedelta(days=2)).isoformat(),
                    action="scan", error="offline")
        page = self.dashboard(1024, responses={"/admin.search_maintenance": dict(last=last)})
        page.locator('#library-maintenance [data-kind="search"] [data-job="scan"]:enabled').wait_for(state="attached")
        page.locator('#ad-health[data-state="ok"]').wait_for()
        self.assertEqual(page.locator('[data-check="search"]').inner_text(), "已完成")

    def test_cache_inventory_does_not_clear_coverage_findings(self):
        previous = (datetime.now().astimezone() - timedelta(days=2)).isoformat()
        for broken, status in ((0, "warn"), (1, "error")):
            scan = dict(time=previous, action="scan", pages=100, missing_pages=5,
                        covers=30, missing_covers=0, bad_sources=broken)
            page = self.dashboard(1024, responses={"/admin.thumbnail_maintenance": dict(last=scan)})
            page.locator(f'#ad-health[data-state="{status}"]').wait_for()
            self.assertEqual(page.locator('[data-meter="pages"] b').text_content(), "95%")

    def test_daily_verification_refreshes_open_dashboard_and_supersedes_manual_scan(self):
        stamp = datetime.now().astimezone().replace(hour=4, minute=0, second=0, microsecond=0)
        verified = dict(source="scheduled", time=(stamp + timedelta(seconds=8)).isoformat(),
                        covers=60, pages=1000, missing_covers=0, missing_pages=0, bad_sources=0, bad_archives=0)
        old = dict(verified, source="manual", time=(stamp - timedelta(days=1)).isoformat(), missing_pages=40)
        run = dict(time=stamp.strftime("%Y-%m-%d %H:%M:%S"), duration=8, running=True, errors=[],
                   steps=[dict(name="coverage", start=0, duration=8)])
        state = dict(last=dict(old, action="scan"), coverage=old)
        page = self.dashboard(820, history=[run], responses={"/admin.thumbnail_maintenance": state})
        page.locator('#ad-coverage[data-state="warn"]').wait_for(state="attached")
        self.assertIn("手動掃描", page.locator("#ad-coverage").text_content())
        self.assertEqual(page.locator('[data-meter="pages"] b').text_content(), "96%")
        self.assertIn("縮圖驗證", page.locator("#ad-gantt").text_content())
        state["coverage"] = verified
        run.update(running=False, coverage=verified)
        page.evaluate("""run => document.querySelector('#admin-dashboard').dispatchEvent(
            new CustomEvent('monitor-update', { detail: {tasks: [], daily: [run]} }))""", run)
        page.locator('#ad-coverage[data-state="ok"]').wait_for(state="attached")
        self.assertIn("每日排程", page.locator("#ad-coverage").text_content())
        self.assertIn("60 / 60", page.locator("#ad-log").text_content())
        self.assertEqual(page.locator('[data-check="cache"]').get_attribute("data-state"), "ok")
        page.locator('.ad-nav [href="#maintenance"]').click()
        self.assertEqual(page.locator('[data-meter="pages"] b').inner_text(), "100%")
        self.check_width(page)

    def test_verified_counts_with_unreadable_sources_or_missing_pages(self):
        stamp = datetime.now().astimezone().isoformat()
        verified = dict(source="scheduled", time=stamp, covers=25, pages=100, missing_covers=0, missing_pages=2,
                        bad_sources=1, bad_archives=0)
        run = dict(time=datetime.now().strftime("%Y-%m-%d 04:00:00"), duration=10,
                   errors=["coverage/missing", "coverage/source"], coverage=verified,
                   steps=[dict(name="coverage", start=0, duration=10)])
        page = self.dashboard(390, history=[run], responses={"/admin.thumbnail_maintenance": dict(coverage=verified)})
        page.locator('#ad-coverage[data-state="error"]').wait_for(state="attached")
        self.assertIn("原始封面異常 1", page.locator("#ad-coverage").text_content())
        self.assertIn("仍有縮圖缺漏", page.locator("#ad-log").text_content())
        self.assertIn("內頁 98 / 100", page.locator("#ad-log").text_content())
        self.assertEqual(page.locator('[data-meter="covers"] b').text_content(), "—")
        self.assertEqual(page.locator('[data-meter="pages"] b').text_content(), "98%")
        self.assertEqual(page.locator('[data-check="cache"]').get_attribute("data-state"), "error")
        page.locator('.ad-nav [href="#maintenance"]').click()
        self.check_width(page)

    def test_incomplete_verification_only_shows_last_valid_counts(self):
        previous = dict(time=datetime.now().astimezone().isoformat(), source="scheduled", pages=12, missing_pages=0,
                        covers=10, missing_covers=2, bad_archives=1, bad_sources=0)
        for data, level, label, covers in (
                (None, "idle", "Not verified", "—"),
                (dict(interrupted=True), "warn", "Verification interrupted", "—"),
                (dict(previous, stale=True, bad_archives=0), "warn", "Out of date", "80%"),
                (dict(previous, interrupted=True), "error", "Previous result", "80%")):
            with self.subTest(data=data):
                state = dict(last=dict(previous, action="scan"), coverage=data)
                page = self.dashboard(1024, locale="en", responses={"/admin.thumbnail_maintenance": state})
                page.locator(f'#ad-coverage[data-state="{level}"]').wait_for(state="attached")
                self.assertIn(label, page.locator("#ad-coverage").text_content())
                self.assertEqual(page.locator('[data-meter="covers"] b').text_content(), covers)
                if level == "error":
                    self.assertEqual(page.locator('[data-meter="pages"] b').text_content(), "—")

    def test_empty_thumbnail_group_and_small_remaining_gap_are_not_complete(self):
        data = dict(time=datetime.now().astimezone().isoformat(), source="manual", covers=0, missing_covers=0,
                    pages=100000, missing_pages=1, bad_archives=0, bad_sources=0)
        page = self.dashboard(1024, responses={"/admin.thumbnail_maintenance": dict(coverage=data)})
        page.locator('#ad-coverage[data-state="warn"]').wait_for(state="attached")
        self.assertEqual(page.locator('[data-meter="covers"] b').text_content(), "—")
        self.assertEqual(page.locator('[data-meter="pages"] b').text_content(), ">99.99%")
        self.assertIn("缺少 1", page.locator("#ad-coverage").text_content())

    def test_refresh_does_not_change_cleanup_confirmation_or_flag_disabled_generator(self):
        stamp = datetime.now().astimezone().isoformat()
        old = dict(time=stamp, action="scan", bytes=10, cover_files=1, content_files=0, cover_rows=0)
        state = dict(last=old, token="preview-a", expires=60, coverage=None)
        page = self.dashboard(1024, responses={"/admin.thumbnail_maintenance": state})
        page.locator('.ad-nav [href="#maintenance"]').click()
        card = page.locator('[data-kind="cache"]')
        card.locator('[data-job="cleanup"]').click()
        state.update(token="preview-b", coverage=dict(time=stamp, source="scheduled", pages=100, missing_pages=100,
                                                      covers=10, missing_covers=0, bad_archives=1, bad_sources=0))
        card.evaluate("""node => {
            node.querySelector('[data-job="pages"]').remove();
            node.dispatchEvent(new Event('coverage-refresh'));
        }""")
        page.locator('#ad-coverage[data-state="ok"]').wait_for(state="attached")
        self.assertEqual(page.locator('[data-meter="pages"] small').text_content(), "未啟用")
        page.locator('#library-maintenance dialog input[required]').check()
        page.locator('#library-maintenance dialog button[type="submit"]').click()
        self.assertIn("重新掃描", card.locator("[data-status]").inner_text())

    def test_unverified_snapshot_does_not_confirm_health(self):
        row = dict(created=datetime.now().astimezone().isoformat(), valid=None, bytes=100)
        page = self.dashboard(1024, responses={"/admin.snapshots_api": dict(snapshots=[row])})
        page.locator('#ad-health[data-state="warn"]').wait_for()
        self.assertIn("未驗證", page.locator('[data-check="snap"]').inner_text())

    def test_new_install_shows_plan_not_completed_jobs(self):
        page = self.dashboard(820, history=[], responses={
            "/admin.snapshots_api": dict(snapshots=[], last=None),
            "/admin.database_maintenance": dict(backups=0),
        })
        page.locator('#ad-health[data-state="warn"]').wait_for()
        self.assertTrue(page.locator(".ad-planned").is_visible())
        self.assertEqual(page.locator(".ad-step").count(), 0)
        self.assertEqual(page.locator('.ad-days [data-state="idle"]').count(), 30)

    def test_missing_and_failed_reports_do_not_show_success(self):
        now = datetime.now().strftime("%Y-%m-%d 04:00:00")
        failed = dict(time=now, duration=10, errors=["database/failed"], steps=[])
        for history in ([], [failed]):
            with self.subTest(history=history):
                page = self.dashboard(1024, history=history)
                page.locator("#ad-snapshots .ad-total").wait_for()
                state = page.locator("#ad-health").get_attribute("data-state")
                self.assertIn(state, ("warn", "error") if history else ("idle", "warn"))
