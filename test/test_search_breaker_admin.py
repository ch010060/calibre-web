"""Exercise search availability independently of scan results or warmup status."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager

if __package__:
    from . import test_admin_dashboard as dashboard
else:
    import test_admin_dashboard as dashboard


def availability(meili="closed", ai="closed"):
    return {key: dict(state=state, retry_after=15 if state == "open" else 0)
            for key, state in (("meili", meili), ("ai", ai))}


class SearchBreakerAdminTest(unittest.TestCase):
    def test_only_admin_live_monitor_reads_breakers(self):
        from cps import search_breaker, search_cache, tasks_status

        app = Flask(__name__)
        app.secret_key = "test"
        login = LoginManager(app)

        @login.request_loader
        def account(req):
            return SimpleNamespace(is_authenticated=True, role_admin=lambda: req.headers.get("Role") == "admin")

        app.add_url_rule("/monitor", view_func=tasks_status.monitor)
        worker = SimpleNamespace(tasks=[], is_alive=lambda: True)
        client = app.test_client()
        headers = {"Role": "admin"}
        data = availability(ai="open")
        with patch.object(tasks_status.WorkerThread, "get_instance", return_value=worker), \
                patch.object(tasks_status.task_monitor, "scope", return_value=("test", "test")), \
                patch.object(tasks_status.maintenance_history, "history", return_value=[]), \
                patch.object(search_cache, "stats", return_value={}), \
                patch.object(search_breaker, "snapshot", return_value=data) as snapshot:
            self.assertNotIn("search_breakers", client.get("/monitor?live=1").json)
            self.assertNotIn("search_breakers", client.get("/monitor?recent=1", headers=headers).json)
            snapshot.assert_not_called()
            response = client.get("/monitor?live=1", headers=headers)
            self.assertTrue(response.cache_control.no_store)
            self.assertEqual(response.json["search_breakers"], data)
            snapshot.assert_called_once()

    @unittest.skipUnless(dashboard.sync_playwright, "Browser probes need Playwright")
    def test_dashboard_updates_and_clears_fallback_without_touching_index_status(self):
        with dashboard.sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport=dict(width=820, height=1080), has_touch=True)
            page.set_default_timeout(4000)
            html = dashboard.dashboard_page()
            monitor = dict(tasks=[], activities=[], history=[], worker_alive=True,
                           search_breakers=availability(ai="open"))
            page.route("**/*", lambda route: dashboard.serve_dashboard(route, html, {"/tasks.monitor": monitor}))
            page.goto(dashboard.SITE)
            page.locator('#ad-health[data-state="warn"]').wait_for()
            self.assertIn("關鍵字搜尋", page.locator("#ad-health").inner_text())
            page.locator('.ad-nav [href="#maintenance"]').tap()
            notice = page.locator('[data-check="search-service"]')
            notice.wait_for()
            for state, label in (("open", "內建搜尋"), ("ready", "下次搜尋"), ("half_open", "正在確認"),
                                 ("closed", "")):
                monitor["search_breakers"] = availability(meili=state)
                page.evaluate("""detail => document.querySelector('#admin-dashboard').dispatchEvent(
                    new CustomEvent('monitor-update', {detail}))""", monitor)
                self.assertEqual(notice.is_visible(), bool(label))
                self.assertIn(label, notice.text_content())
                self.assertEqual(page.locator('[data-check="search"]').get_attribute("data-state"), "ok")
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertNotIn("搜尋備援", page.locator("#ad-health").text_content())
            browser.close()
