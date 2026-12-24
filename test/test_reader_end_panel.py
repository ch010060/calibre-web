"""Reading queue controls must not turn pages or close the reader accidentally."""
import unittest
from pathlib import Path

from jinja2 import Template

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


ROOT = Path(__file__).resolve().parents[1] / "cps"


@unittest.skipUnless(sync_playwright, "Requires Playwright")
class ReaderEndPanelTest(unittest.TestCase):
    def test_reader_end_panel(self):
        with sync_playwright() as pw:
            for engine, options in ((pw.chromium, {"channel": "chrome"}), (pw.webkit, {})):
                with self.subTest(engine=engine.name), engine.launch(**options) as browser:
                    self.check_panel(browser.new_page())

    def check_panel(self, page):
        def load(zh):
            html = Template((ROOT / "templates/reader_end.html").read_text()).render(traditional=zh)
            page.set_content('<!doctype html><button id="start">Read</button>' + html)
            for css in ("libs/normalize", "main", "kthoom", "personal-shelves", "reader-end"):
                page.add_style_tag(path=str(ROOT / "static/css" / (css + ".css")))
            page.add_script_tag(path=str(ROOT / "static/js/reader-end.js"))
            page.evaluate("""() => {
                window.actions = [];
                document.onkeydown = () => actions.push("turn");
                window.show = (index, overrides) => {
                    const items = Array.from({length: 60}, (_, i) => ({
                        id: i + 1, title: "Volume " + i, pages: 26, author: "Author", language: "中文"
                    }));
                    readerEnd.open({source:"進階搜尋", current:{...items[index], page:26}, items, index,
                        finished:true, synced:true, read:item => actions.push(item.id),
                        back:() => actions.push("back"), gallery:() => actions.push("gallery"),
                        settings:() => actions.push("settings"), close:() => actions.push("close"),
                        ...overrides});
                };
            }""")

        load(True)
        page.focus("#start")
        page.evaluate("show(27)")
        self.assertEqual(page.inner_text("#end-state"), "已讀完")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("Escape")
        page.wait_for_function("actions.length")
        self.assertEqual(page.evaluate("actions"), ["close"])
        self.assertEqual(page.evaluate("document.activeElement.id"), "start")
        for width, height in ((1440, 900), (1024, 1366), (390, 844), (844, 390), (320, 568)):
            page.set_viewport_size(dict(width=width, height=height))
            page.evaluate("show(27, {paginated:true})")
            page.evaluate("readerEnd.setWarm('ready')")
            self.assertIn("已預抓", page.inner_text("#end-warm"))
            self.assertIn("本頁", page.inner_text("#end-index"))
            page.click("#end-list-toggle")
            self.assertTrue(page.locator("#reader-end").evaluate("el => el.scrollWidth <= el.clientWidth"))
            self.assertTrue(page.locator("#end-previous").is_visible())
            page.click("#end-previous")
            self.assertEqual(page.evaluate("actions.at(-1)"), 27)
            self.assertFalse(page.evaluate("readerEnd.isOpen()"))
        page.evaluate("show(58, {atEnd:false, expand:true})")
        self.assertTrue(page.is_visible("#end-books"))
        page.click("#end-next")
        self.assertEqual(page.evaluate("actions.at(-1)"), 60)
        page.evaluate("show(59, {finished:false, more:() => actions.push('more')})")
        self.assertEqual(page.inner_text("#end-state"), "已到末頁")
        self.assertFalse(page.is_visible("#end-next"))
        page.click("#end-more")
        self.assertEqual(page.evaluate("actions.at(-1)"), "more")
        page.evaluate("show(0, {items:[], unavailable:true})")
        self.assertIn("重試", page.inner_text("#end-empty"))
        page.click("#end-close")
        page.wait_for_function("actions.at(-1) === 'close'")
        page.evaluate("""show(0, {items:[{title:"One"},{title:"Two", cover:"https://other.invalid/cover"}]})""")
        self.assertFalse(page.is_visible("#end-cover"))
        page.click("#end-back")
        self.assertEqual(page.evaluate("actions.at(-1)"), "back")
        load(False)
        page.evaluate("""show(0, {items:[], back:null, synced:false, current:{title:"<b>Title</b>"}})""")
        self.assertEqual(page.inner_text("#end-title"), "<b>Title</b>")
        self.assertIn("No more", page.inner_text("#end-empty"))
        for selector in ("#end-source", "#end-back", "#end-next", "#end-sync", "#end-more"):
            self.assertFalse(page.is_visible(selector))
        page.click("#end-gallery")
        self.assertEqual(page.evaluate("actions"), ["gallery"])
