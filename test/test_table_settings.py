"""Use the bundled table plugin, including admin columns with duplicate fields."""
from unittest import TestCase, skipUnless

if __package__:
    from .test_library_controls import SITE, serve_library, sync_playwright
else:
    from test_library_controls import SITE, serve_library, sync_playwright


@skipUnless(sync_playwright, "Browser probes need Playwright")
class TableSettingsTest(TestCase):
    def test_switch_sends_only_changed_preference(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            for table, fields, expected in (
                ("books", '<th data-field="title">Title</th><th data-field="authors">Authors</th>', "authors"),
                ("user", '<th data-field="role" data-name="admin_role">Admin</th>'
                         '<th data-field="role" data-name="upload_role">Upload</th>', "upload_role")
            ):
                with self.subTest(table=table):
                    page = browser.new_page()
                    page.set_default_timeout(4000)
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    html = f"""<table id="{table}-table"><thead><tr>
                        <th data-field="id" data-name="id">ID</th>{fields}</tr></thead></table>
                        <script src="/static/js/libs/jquery.min.js"></script>
                        <script src="/static/js/libs/bootstrap.min.js"></script>
                        <script src="/static/js/libs/bootstrap-select.min.js"></script>
                        <script src="/static/js/libs/bootstrap-table/bootstrap-table.min.js"></script>
                        <script src="/static/js/table.js"></script>"""
                    page.route("**/*", lambda route: serve_library(route, html))
                    url = SITE + ("/table" if table == "books" else "/admin/usertable")
                    page.route(url, lambda route: route.fulfill(body=html, content_type="text/html"))
                    page.goto(url)
                    column = page.locator(".columns input[data-field]").last
                    for value in ("false", "true"):
                        path = "/ajax/table_settings" if table == "books" else "/ajax/user_table_settings"
                        with page.expect_request(SITE + path) as req:
                            column.click()
                        self.assertEqual(req.value.post_data_json, {expected: value})
                    self.assertEqual(errors, [])
                    page.close()
            browser.close()
