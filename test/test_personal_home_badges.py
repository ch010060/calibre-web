"""A language preference change refreshes card labels without reloading pictures."""
from unittest import TestCase, skipUnless

from sqlalchemy import text

if __package__:
    from . import test_home_density as fixture
else:
    import test_home_density as fixture

from cps import ub


@skipUnless(fixture.sync_playwright, "Browser probes need Playwright")
class HomeLanguageTest(TestCase):
    def test_restored_home_and_history_use_the_current_language_preference(self):
        playwright = fixture.sync_playwright().start()
        self.addCleanup(playwright.stop)
        browser = playwright.chromium.launch(channel="chrome")
        self.addCleanup(browser.close)
        site = fixture.HomeDensityTest()
        self.addCleanup(site.doCleanups)
        site.browser = browser
        site.setUp()
        with site.base.engine.begin() as conn:
            conn.execute(text("INSERT INTO languages VALUES (1,'zho'), (2,'jpn')"))
            conn.execute(text("INSERT INTO books_languages_link VALUES (1,1), (2,2)"))
        user = site.base.session.query(ub.User).filter_by(id=1)
        sizes = {"sizes": {"phone": 112}}
        user.update({"view_settings": {"personal_home": sizes}})
        site.base.session.commit()
        page = site.visit(390, 844, touch=True)
        flags = page.locator("[data-kind=reading] .ph-cover .book-language-flag")
        self.assertEqual(flags.all_text_contents(), ["中文"])
        self.assertTrue(flags.evaluate("""el => {
            const hint = el.parentElement.querySelector("svg").getBoundingClientRect();
            const flag = el.getBoundingClientRect();
            return hint.bottom <= flag.top || hint.right <= flag.left;
        }"""))
        page.evaluate("window.lead = document.querySelector('[data-kind=reading] img')")
        user.update({"view_settings": {"personal_home": sizes, "language_badges": ["ja"]}})
        site.base.session.commit()
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.locator("[data-kind=reading] .book-language-flag[data-language=ja]").wait_for()
        self.assertEqual(flags.all_text_contents(), ["日文"])
        self.assertTrue(page.evaluate("lead.isConnected"))
        page.goto(fixture.SITE + "/reading-history")
        history = page.locator(".ph-thumb .book-language-flag")
        history.wait_for()
        self.assertEqual(history.all_text_contents(), ["日文"])
        self.assertEqual(history.evaluate("el => getComputedStyle(el).pointerEvents"), "none")
        self.assertTrue(history.evaluate("""el => {
            const flag = el.getBoundingClientRect();
            const cover = el.parentElement.getBoundingClientRect();
            return flag.width > 0 && flag.left >= cover.left && flag.right <= cover.right;
        }"""))
