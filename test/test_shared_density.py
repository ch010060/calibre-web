"""Exercise shared cover sizing with real templates and isolated user records."""
from unittest import TestCase, skipUnless
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import test_personal_home as fixture
    from .test_library_controls import SITE, library_page, serve_library, sync_playwright
else:
    import test_personal_home as fixture
    from test_library_controls import SITE, library_page, serve_library, sync_playwright

from cps import ub


@skipUnless(sync_playwright, "Browser probes need Playwright")
class SharedDensityTest(TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.base = fixture.HomeTest()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.writes = []

    def density_context(self, width=1440, height=900, touch=False):
        context = self.browser.new_context(viewport=dict(width=width, height=height), has_touch=touch)
        self.addCleanup(context.close)
        context.set_default_timeout(5000)
        context.add_init_script("""
            localStorage.setItem('caliBlur.sidebar.1.landscape', 'collapsed');
            localStorage.setItem('caliBlur.sidebar.2.landscape', 'collapsed');
            // Record the first visible grid frame, before deferred scripts can correct a flash.
            if (location.pathname !== '/') requestAnimationFrame(function measureGrid() {
                const grid = document.querySelector('#row-grid');
                if (grid?.offsetWidth) {
                    window.firstColumns = getComputedStyle(grid).gridTemplateColumns.split(' ').length;
                } else if (!document.querySelector('#row-list')?.offsetWidth) {
                    requestAnimationFrame(measureGrid);
                }
            });
        """)
        return context

    def density_tab(self, context, path, account=1):
        def respond(route):
            req = route.request
            url = urlsplit(req.url)
            if url.path in ("/ajax/personal-home", "/web.home_action"):
                data = req.post_data_json
                if data["action"] == "size":
                    self.writes.append(data)
                reply = self.base.post(uid=account, **data)
                return route.fulfill(status=reply.status_code, json=reply.json)
            if url.path == "/":
                reply = self.base.client.get("/", headers={"X-Account": str(account)})
                return route.fulfill(content_type="text/html", body=reply.data)
            section = url.path.split("/")[1]
            if section in ("newest", "author", "category", "personal-favorite", "smart"):
                args = {k: v[0] for k, v in parse_qs(url.query).items()}
                user = self.base.session.query(ub.User).filter_by(id=account).one()
                books = [(f"Demo {i}", "Writer") for i in range(60)] if section == "personal-favorite" else None
                html = library_page(section=section, account=account, user_settings=user.view_settings,
                                    books=books, metadata=True, params=args, total=12 if args.get("quick") else 240,
                                    current=2 if url.path.endswith("/7/2") else 1)
                return route.fulfill(content_type="text/html", body=html)
            return serve_library(route, "")

        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        self.addCleanup(self.assertEqual, errors, [])
        page.route("**/*", respond)
        page.goto(SITE + path)
        return page

    def expected_columns(self, page, count):
        page.wait_for_function(r"""count => {
            const grid = document.getElementById('row-grid');
            const label = document.querySelector('.ph-count')?.innerText;
            return Number(label?.match(/\d+/)?.[0]) === count &&
                (!grid || getComputedStyle(grid).gridTemplateColumns.split(' ').length === count);
        }""", arg=count)

    def test_grid_syncs_with_home_and_other_grids_only_on_apply(self):
        context = self.density_context()
        home = self.density_tab(context, "/")
        grid = self.density_tab(context, "/newest")
        shelf = self.density_tab(context, "/personal-favorite")
        separate = self.density_tab(context, "/category", account=2)
        shelf.locator(".ph-count").click()
        grid.locator(".ph-count").click()
        grid.locator(".ph-range input").press("End")
        self.expected_columns(grid, 10)
        self.expected_columns(home, 5)
        self.assertFalse(self.writes)
        grid.locator(".ph-size-actions .ph-resume").click()
        self.expected_columns(home, 10)
        self.expected_columns(shelf, 10)
        self.assertEqual(shelf.locator(".ph-range input").input_value(), "10")
        shelf.locator(".ph-size-actions .ph-resume").click()
        self.expected_columns(separate, 5)
        grid.locator("#gallery-navigation-toggle").click()
        grid.wait_for_function("""() => getComputedStyle(document.querySelector('#row-grid'))
            .gridTemplateColumns.split(' ').length < 10""")
        grid.locator("#gallery-navigation-toggle").click()
        self.expected_columns(grid, 10)
        self.assertEqual(len(self.writes), 1)
        # Keep the first visible book anchored when another tab changes the grid.
        book = shelf.locator('#row-grid [data-book-id="31"]').first
        before = book.evaluate("""book => {
            const pane = book.closest('.col-sm-10');
            const toolbar = pane.querySelector('.library-toolbar');
            pane.scrollTop += book.getBoundingClientRect().top - toolbar.getBoundingClientRect().bottom;
            return book.getBoundingClientRect().top;
        }""")
        self.assertLess(before, 400)
        home.locator(".ph-count").click()
        home.locator(".ph-size-actions button").first.click()
        home.locator(".ph-size-actions .ph-resume").click()
        self.expected_columns(grid, 5)
        self.expected_columns(shelf, 5)
        self.assertAlmostEqual(book.bounding_box()["y"], before, delta=2)
        self.assertEqual(self.base.payload()["sizes"], {"desktop": 0})
        self.assertEqual(self.base.payload(uid=2)["sizes"], {})

    def test_stale_home_cannot_refresh_from_another_account(self):
        self.assertEqual(self.base.post("size", uid=2, device="desktop", width=125).status_code, 200)
        home = self.density_tab(self.density_context(), "/")
        self.expected_columns(home, 5)

        def switched_account(route):
            body = route.request.post_data_json
            if body["action"] != "shelves":
                return route.fallback()
            reply = self.base.post(uid=2, **body)
            return route.fulfill(status=reply.status_code, body=reply.data, content_type=reply.content_type)

        home.route("**/ajax/personal-home", switched_account)
        with home.expect_response(lambda r: r.url.endswith("/ajax/personal-home") and
                                  r.request.post_data_json["action"] == "shelves") as refresh:
            home.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.assertEqual(refresh.value.status, 409)
        self.expected_columns(home, 5)
        self.assertEqual(self.base.payload(uid=2)["sizes"], {"desktop": 125})

    def test_list_height_and_filtered_grid_survive_navigation(self):
        self.assertEqual(self.base.post("size", device="desktop", width=125).status_code, 200)
        page = self.density_tab(self.density_context(), "/author")
        page.locator("#row-list").wait_for()
        self.assertFalse(page.locator(".ph-count").is_visible())
        page.select_option("#library-density", "tight")
        page.locator("#grid-button").click()
        self.expected_columns(page, 10)
        page.fill("[name=quick]", "Book")
        page.wait_for_url("**/*quick=Book")
        self.assertEqual(page.locator("#row-grid .book").count(), 12)
        self.expected_columns(page, 10)
        page.locator("#library-filter button[type=reset]").click()
        page.locator(".library-toolbar .library-next").click()
        page.wait_for_url("**/7/2?*")
        page.wait_for_function("window.firstColumns !== undefined")
        self.assertEqual(page.evaluate("window.firstColumns"), 10)
        self.expected_columns(page, 10)
        page.locator("#list-button").click()
        self.assertEqual(page.locator("#row-list").get_attribute("data-density"), "tight")
        self.assertFalse(self.writes)

    def test_touch_density_follows_rotation_and_sidebar(self):
        for width, height, limit, device in [(1024, 1366, 8, "tablet"), (390, 844, 3, "phone")]:
            page = self.density_tab(self.density_context(width, height, True), "/smart")
            trigger = page.locator(".ph-count")
            trigger.tap()
            page.locator(".ph-range input").press("End")
            self.expected_columns(page, limit)
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertGreaterEqual(trigger.bounding_box()["height"], 44)
            page.locator(".ph-size-actions .ph-resume").tap()
            page.locator(".ph-range input").wait_for(state="hidden")
            self.assertEqual(self.writes[-1]["device"], device)
            page.set_viewport_size(dict(width=height, height=width))
            page.wait_for_function("""n => getComputedStyle(document.querySelector('#row-grid'))
                .gridTemplateColumns.split(' ').length > n""", arg=limit)
            self.assertGreaterEqual(page.locator("#row-grid .book").first.bounding_box()["width"], 111.5)
            page.set_viewport_size(dict(width=width, height=height))
            self.expected_columns(page, limit)
            trigger.tap()
            page.locator(".ph-range button").first.tap()
            self.expected_columns(page, limit - 1)
            page.locator(".ph-size-actions button").nth(1).tap()
            self.expected_columns(page, limit)
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(set(self.base.payload()["sizes"]), {"tablet", "phone"})
