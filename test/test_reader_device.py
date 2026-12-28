"""Reader controls have independent account, device and guest preferences."""
import unittest

if __package__:
    from . import test_reader_navigation as navigation
    from . import test_reader_preferences as api
    from . import test_reader_preferences_ui as ui
else:
    import test_reader_navigation as navigation
    import test_reader_preferences as api
    import test_reader_preferences_ui as ui


class ReaderDeviceApiTest(unittest.TestCase):
    setUp = api.ReaderPreferencesTest.setUp
    url = api.ReaderPreferencesTest.url
    post = api.ReaderPreferencesTest.post

    def test_scope_never_syncs_and_invalid_controls_reject_the_whole_patch(self):
        saved = dict(profile="onehand", lens=False, dense=True)
        self.assertEqual(self.post(action="save", settings=saved).json["settings"], saved)
        for invalid in ({"scope": "device"}, {"profile": "unknown"}, {"dense": 0}, {"lens": 1}):
            self.assertEqual(self.post(action="save", settings=dict(direction=1, **invalid), sequence=2).status_code, 400)
        self.assertEqual(self.post().json["settings"], saved)
        self.assertEqual(self.post(uid=2).json["settings"], {})


@unittest.skipUnless(ui.sync_playwright, "Browser probes need Playwright")
class ReaderDeviceTest(unittest.TestCase):
    setUpClass = classmethod(ui.ReaderPreferencesUITest.setUpClass.__func__)
    setUp = ui.ReaderPreferencesUITest.setUp
    open_reader = ui.ReaderPreferencesUITest.open_reader
    tearDown = ui.ReaderPreferencesUITest.tearDown

    def test_overrides_survive_reload_and_do_not_leak_to_another_device(self):
        desktop = self.open_reader()
        tablet = self.open_reader(touch=True)
        local = dict(scope="device", profile="onehand", lens=False, dense=True)
        tablet.evaluate("v => readerDevice.update(v)", local)
        tablet.evaluate("settings.theme='dark'; kthoom.saveSettings()")
        tablet.wait_for_load_state("networkidle")
        self.assertEqual(self.writes, [{"theme": "dark"}])
        tablet.reload()
        tablet.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        self.assertEqual(tablet.evaluate("readerDevice.read()"), local)
        self.assertEqual(desktop.evaluate("readerDevice.read().profile"), "standard")
        desktop.evaluate("readerDevice.update({scope:'account'})")
        with desktop.expect_response(self.url.rstrip("/") + ui.API):
            desktop.evaluate("readerDevice.update({profile:'turn'})")
        self.assertEqual(self.writes, [{"theme": "dark"}, {"profile": "turn"}])
        with tablet.expect_response(self.url.rstrip("/") + ui.API):
            tablet.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        tablet.wait_for_load_state("networkidle")
        self.assertEqual(tablet.evaluate("readerDevice.read()"), local)
        self.assertEqual(tablet.evaluate("readerDevice.update({scope:'account'})"),
                         dict(scope="account", profile="turn", lens=True, dense=False))
        self.assertEqual(tablet.evaluate("readerDevice.update({scope:'device'})"), local)
        self.assertEqual(len(self.writes), 2)

    def test_retry_preserves_device_edits_while_account_save_is_pending(self):
        self.unavailable = True
        page = self.open_reader()
        page.evaluate("readerDevice.update({scope:'account', dense:true})")
        page.wait_for_function("!document.getElementById('reader-settings-retry').hidden")
        page.evaluate("readerDevice.update({scope:'device', dense:false})")
        self.unavailable = False
        page.evaluate("document.getElementById('reader-settings-retry').click()")
        page.wait_for_function("document.getElementById('reader-settings-retry').hidden")
        self.assertEqual(self.writes, [{"dense": True}, {"dense": True}])
        self.assertFalse(page.evaluate("readerDevice.read().dense"))
        self.assertTrue(page.evaluate("readerDevice.update({scope:'account'}).dense"))

    def test_device_buttons_update_open_tabs_without_remote_saves_or_page_redraws(self):
        context = self.browser.new_context(viewport=dict(width=1440, height=940))
        self.addCleanup(context.close)
        context.set_default_timeout(6000)
        first, second = context.new_page(), context.new_page()
        for page in (first, second):
            page.goto(self.url)
            page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        commits = second.evaluate("kthoomRenderStats.commits")
        second.mouse.move(200, 4)
        second.locator("#reader-preferences").click()
        second.locator('[data-pref="profile"][value="turn"]').click()
        second.locator("#pref-lens").click()
        second.locator("#pref-dense").click()
        first.wait_for_function("readerControls.profile() === 'turn' && !readerControls.lensEnabled()")
        first.locator("#reader-navigation.compact").wait_for(state="attached")
        self.assertEqual(second.locator("#pref-lens").get_attribute("aria-checked"), "false")
        self.assertEqual(second.locator("#pref-dense").get_attribute("aria-checked"), "true")
        self.assertEqual(second.evaluate("kthoomRenderStats.commits"), commits)
        self.assertEqual(self.writes, [])


@unittest.skipUnless(navigation.sync_playwright, "Browser probes need Playwright")
class ReaderDeviceGuestTest(unittest.TestCase):
    setUpClass = classmethod(navigation.ReaderNavigationTest.setUpClass.__func__)
    open_reader = navigation.ReaderNavigationTest.open_reader
    wait_page = navigation.ReaderNavigationTest.wait_page
    tearDown = navigation.ReaderNavigationTest.tearDown

    def test_guest_scope_is_local_and_distinct_from_each_account(self):
        page = self.open_reader()
        self.assertFalse(page.evaluate("readerDevice.canSync"))
        self.assertEqual(page.evaluate("readerDevice.update({scope:'account', profile:'turn'})"),
                         dict(scope="device", profile="turn", lens=True, dense=False))
        page.evaluate("createReaderDevice({account:1}).update({profile:'onehand'})")
        self.assertEqual(page.evaluate("createReaderDevice({account:2}).read().profile"), "standard")
        page.reload()
        self.wait_page(page, 1)
        self.assertEqual(page.evaluate("readerDevice.read().profile"), "turn")
        self.assertEqual(page.evaluate("createReaderDevice({account:1}).read().profile"), "onehand")
