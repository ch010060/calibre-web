"""Exercise the whole-snapshot controls against an isolated synthetic API."""
import unittest

from jinja2 import Environment, FileSystemLoader

if __package__:
    from .test_library_controls import ROOT, SITE, serve_library, sync_playwright
else:
    from test_library_controls import ROOT, SITE, serve_library, sync_playwright


def panel(locale):
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.globals.update(_=str, csrf_token=lambda: "csrf", url_for=lambda endpoint: "/" + endpoint)
    content = env.get_template("database_maintenance.html").render(g=dict(user=dict(locale=locale)))
    return ('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/css/libs/bootstrap.min.css">'
            '<link rel="stylesheet" href="/static/css/database-maintenance.css">'
            '<link rel="stylesheet" href="/static/css/snapshots.css">'
            '<div class="container-fluid">' + content + '</div>'
            '<script src="/static/js/database-maintenance.js"></script>'
            '<script src="/static/js/snapshots.js"></script>')


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class SnapshotUITest(unittest.TestCase):
    def test_history(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            for width, locale in ((1440, "zh_Hant_TW"), (820, "zh_Hant_TW"), (390, "zh_Hant_TW"), (360, "en")):
                with self.subTest(width=width, locale=locale):
                    page = browser.new_page(viewport={"width": width, "height": 820}, has_touch=width < 900)
                    page.set_default_timeout(4000)
                    self.check_history(page, locale)
                    page.close()
            browser.close()

    def check_history(self, page, locale):
        html = panel(locale)
        actions = []
        restart = []
        row = dict(id="sample", created="2026-12-01T04:00:00Z", kind="daily", pinned=False,
                   bytes=30000000, books=4000, protected=False, expires=True, valid=True)
        state = dict(snapshots=[row, dict(row, id="old", valid=None, kind="legacy"),
                                dict(row, id="incomplete", valid=False)], automatic=True, last=None)

        def handle(route):
            if route.request.url == SITE + "/admin.database_maintenance":
                return route.fulfill(json={"backups": 2, "latest": "sample"})
            if route.request.url != SITE + "/admin.snapshots_api":
                return serve_library(route, html)
            if route.request.method == "GET":
                if restart:
                    restart.pop()
                    return route.abort()
                return route.fulfill(json=state)
            self.assertEqual(route.request.headers["x-csrftoken"], "csrf")
            action = route.request.post_data_json
            actions.append(action)
            if action["action"] == "pin":
                row.update(pinned=action["pinned"], expires=False)
            if action["action"] == "preview":
                ready = action["id"] == "sample"
                return route.fulfill(json=dict(books=4000, current=3900 if ready else 3901, skipped=100,
                                               added=0 if ready else 1, reason="" if ready else "added",
                                               missing_files=0, ready=ready, token="synthetic"))
            if action["action"] == "restore":
                if locale == "en":
                    restart.append(True)
                state.update(last=dict(id="sample", status="success", skipped=100, backup="safe"))
                return route.fulfill(status=202, json=dict(ok=True))
            return route.fulfill(json=dict(ok=True))

        page.route("**/*", handle)
        if locale == "en":
            page.clock.install()
        page.goto(SITE)
        tw = locale != "en"
        self.assertEqual(page.locator("[data-job=backup]").inner_text(), "完整備份" if tw else "Full backup")
        page.locator("#snapshot-open").click()
        modal = page.locator("#snapshot-history")
        modal.locator("tbody tr").nth(1).wait_for()
        self.assertTrue(modal.evaluate("d => d.scrollWidth <= d.clientWidth && "
                                       "d.querySelector('table').getBoundingClientRect().right <= d.getBoundingClientRect().right"))
        self.assertIn("待驗證" if tw else "Unverified", modal.inner_text())
        self.assertTrue(modal.locator("[data-preview]").last.is_disabled())
        modal.locator("[data-pin]").first.click()
        modal.locator('[data-pin][aria-pressed="true"]').wait_for()
        self.assertEqual(actions[0], dict(action="pin", id="sample", pinned=True))
        modal.locator("[data-preview]").nth(1).click()
        modal.locator("[data-back]").wait_for()
        self.assertFalse(modal.locator("[data-restore]").is_visible())
        self.assertIn("新增的書籍" if tw else "newly added books", modal.inner_text())
        modal.locator("[data-back]").click()
        modal.locator("[data-preview]").first.click()
        restore = modal.locator("[data-restore]")
        restore.wait_for()
        self.assertIn("100", modal.inner_text())
        self.assertFalse(restore.is_enabled())
        self.assertTrue(modal.evaluate("d => d.scrollWidth <= d.clientWidth"))
        self.assertTrue(modal.locator("[data-back]").evaluate("b => document.activeElement === b"))
        modal.locator("input").check()
        if not tw:
            page.clock.fast_forward(601000)
            self.assertFalse(restore.is_enabled())
            modal.locator("[data-back]").click()
            modal.locator("[data-preview]").first.click()
            modal.locator("input").check()
        restore.click()
        modal.get_by_text("還原完成" if tw else "Restore complete", exact=False).first.wait_for(timeout=7000)
        self.assertEqual(sum(item["action"] == "restore" for item in actions), 1)
        self.assertEqual(actions[-1], dict(action="restore", id="sample", token="synthetic", confirm=True))
        page.keyboard.press("Escape")
        self.assertFalse(modal.is_visible())
