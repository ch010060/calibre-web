"""Browser checks for reader seeking, using an isolated 12-page archive and thumbnail service.

python -m unittest discover -s test -p test_reader_navigation.py
"""
import io
import json
import threading
import unittest
from urllib.parse import parse_qs, urlsplit

from flask import request
from PIL import Image
from werkzeug.serving import make_server

if __package__:
    from .test_reader_rendering import QuietHandler, fixture, sample_book, sync_playwright
else:
    from test_reader_rendering import QuietHandler, fixture, sample_book, sync_playwright


@unittest.skipUnless(sync_playwright, "Browser probes need Playwright")
class ReaderNavigationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bookmarks = []
        app = fixture(sample_book(), cls.bookmarks)
        image = io.BytesIO()
        Image.new("RGB", (160, 240), "#215230").save(image, "PNG")

        @app.route("/web.reader_thumbnails")
        def thumbnails():
            if "page" in request.args:
                return image.getvalue(), {"Content-Type": "image/png"}
            # Server positions deliberately disagree with the reader's natural order.
            names = ["._00.png"] + [f"{i:02}.png" for i in reversed(range(12))]
            return {"names": names, "revision": "nav"}

        server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler)
        cls.addClassCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/"
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(channel="chrome", headless=True)
        cls.addClassCleanup(cls.browser.close)

    def open_reader(self, touch=False, **settings):
        self.bookmarks.clear()
        self.requests = []
        self.errors = []
        viewport = {"width": 834, "height": 1194} if touch else {"width": 1440, "height": 940}
        page = self.browser.new_page(viewport=viewport, has_touch=touch)
        self.addCleanup(page.close)
        page.set_default_timeout(6000)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("request", lambda req: self.requests.append(urlsplit(req.url)))
        config = {"prefetch": 0, "direction": 0, "autoFullscreen": 0, **settings}
        page.add_init_script(f"localStorage.kthoomSettings = JSON.stringify({json.dumps(config)})")
        page.goto(self.url)
        self.wait_page(page, 1)
        # Navigation tests operate the controls after an explicit reveal.
        if touch:
            page.touchscreen.tap(417, 597)
        else:
            page.mouse.move(200, 4)
        page.locator("#titlebar.controls-visible").wait_for()
        return page

    def tearDown(self):
        self.assertFalse(self.errors)

    def wait_page(self, page, number):
        page.wait_for_function("i => window.__kthoomRenderStats?.committedPage === i", arg=number - 1)

    def seek_point(self, page, fraction):
        box = page.locator("#reader-seek").bounding_box()
        return box["x"] + box["width"] * fraction, box["y"] + box["height"] / 2

    def wait_thumbnails(self, page, count):
        page.locator("#reader-preview").wait_for()
        page.wait_for_function("""count => {
            const images = Array.from(document.querySelectorAll('#reader-preview img'));
            return images.length === count && images.every(img => img.naturalWidth === 160);
        }""", arg=count)

    def test_hover_and_cancel_at_last_page_do_not_decode_or_mark_read(self):
        page = self.open_reader()
        page.wait_for_load_state("networkidle")
        before = page.evaluate("[currentImage, savedPage, kthoomRenderStats.commits]")
        self.requests.clear()
        page.mouse.move(*self.seek_point(page, .99))
        self.wait_thumbnails(page, 1)
        thumbs = [parse_qs(req.query) for req in self.requests
                  if req.path == "/web.reader_thumbnails" and req.query]
        self.assertEqual(thumbs, [{"page": ["2"], "v": ["nav"]}])
        page.mouse.down()
        self.wait_thumbnails(page, 7)
        page.keyboard.press("Escape")
        page.mouse.up()
        page.locator("#reader-preview").wait_for(state="hidden")
        self.assertEqual(page.url, self.url)
        self.assertEqual(page.evaluate("[currentImage, savedPage, kthoomRenderStats.commits]"), before)
        self.assertEqual(self.bookmarks, [0])
        self.assertFalse([req for req in self.requests if req.path != "/web.reader_thumbnails"])
        self.assertEqual(sum(req.path == "/web.reader_thumbnails" and not req.query
                             for req in self.requests), 1)

    def test_drag_and_toc_history_skip_normal_turns_and_do_not_navigate_browser(self):
        page = self.open_reader()
        length = page.evaluate("history.length")
        page.mouse.move(*self.seek_point(page, .01))
        page.mouse.down()
        page.mouse.move(*self.seek_point(page, 5 / 11), steps=5)
        self.wait_thumbnails(page, 7)
        self.assertEqual(page.evaluate("currentImage"), 0)
        page.mouse.up()
        self.wait_page(page, 6)
        page.locator("#mainContent").focus()
        page.keyboard.press("ArrowRight")
        self.wait_page(page, 7)
        page.locator("#slider").click()
        page.locator("#thumbnails a[data-page='3']").click()
        self.wait_page(page, 3)
        if page.locator("#sidebar.open").count():
            page.locator("#slider").click()
        page.locator("#reader-jump-back").click()
        self.wait_page(page, 7)
        page.keyboard.press("Backspace")
        self.wait_page(page, 1)
        self.assertEqual(page.evaluate("history.length"), length)
        self.assertEqual(page.url, self.url)

    def test_exact_page_edit_and_step_buttons_only_commit_on_confirmation(self):
        page = self.open_reader()
        field = page.locator("#reader-page-input")
        page.locator("#reader-page").click()
        field.fill("9")
        page.locator("#reader-step-next").click()
        self.assertEqual(field.input_value(), "10")
        page.locator("#reader-step-prev").click()
        self.assertEqual(field.input_value(), "9")
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])
        field.press("Enter")
        self.wait_page(page, 9)
        page.locator("#reader-page").click()
        field.fill("12")
        field.press("Backspace")
        self.assertEqual(field.input_value(), "1")
        field.press("Escape")
        field.wait_for(state="hidden")
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [8, 8])
        page.locator("#reader-jump-back").click()
        self.wait_page(page, 1)

    def test_resize_round_trip_preserves_position_without_bookmarking(self):
        for mode in (0, 1, 2):
            with self.subTest(mode=mode):
                page = self.open_reader(pageDisplay=mode, fitMode=87)
                page.evaluate("readerNavigation.jump(3)")
                self.wait_page(page, 3)
                page.wait_for_load_state("networkidle")
                page.evaluate("""() => {
                    const box = pageSlots[2].getBoundingClientRect();
                    mainContent.scrollTop += box.top - mainContent.getBoundingClientRect().top +
                        box.height * 0.53 - mainContent.clientHeight / 2;
                }""")
                page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                before = list(self.bookmarks)
                for width, height in [(834, 1194), (1440, 940)]:
                    commits = page.evaluate("kthoomRenderStats.commits")
                    page.set_viewport_size(dict(width=width, height=height))
                    page.wait_for_function("n => kthoomRenderStats.commits > n", arg=commits)
                    self.assertEqual(page.evaluate("[currentImage, savedPage]"), [2, 2])
                center = page.evaluate("""() => {
                    const box = pageSlots[2].getBoundingClientRect();
                    return (mainContent.getBoundingClientRect().top + mainContent.clientHeight / 2 - box.top)
                        / box.height;
                }""")
                self.assertAlmostEqual(center, .53, delta=.03)
                self.assertEqual(self.bookmarks, before)
                page.close()

    def test_spread_anchors_to_taller_second_page(self):
        page = self.open_reader(pageDisplay=2, fitMode=87)
        page.evaluate("readerNavigation.jump(2)")
        self.wait_page(page, 2)
        self.assertEqual(page.evaluate("kthoomRenderStats.displayed"), [1, 2])
        page.add_style_tag(content="""
            #mainContent canvas[data-page='1'] { height: 360px !important; }
            #mainContent canvas[data-page='2'] { height: 1800px !important; }
        """)
        page.evaluate("mainContent.scrollTop = 630")
        page.wait_for_function("prevScrollPosition === 630")
        for width, height in [(834, 1194), (1440, 940)]:
            commits = page.evaluate("kthoomRenderStats.commits")
            page.set_viewport_size(dict(width=width, height=height))
            page.wait_for_function("n => kthoomRenderStats.commits > n", arg=commits)
        self.assertAlmostEqual(page.evaluate("mainContent.scrollTop"), 630, delta=1)

    def test_strip_horizontal_position_survives_intermediate_fit(self):
        page = self.open_reader(pageDisplay=1, fitMode=72)
        page.evaluate("readerNavigation.jump(3)")
        self.wait_page(page, 3)
        for width, height, left in [(520, 1200, 0), (1200, 520, 0), (520, 1200, 205)]:
            commits = page.evaluate("kthoomRenderStats.commits")
            page.set_viewport_size(dict(width=width, height=height))
            page.wait_for_function("n => kthoomRenderStats.commits > n", arg=commits)
            page.wait_for_load_state("networkidle")
            self.assertAlmostEqual(page.evaluate("mainContent.scrollLeft"), left, delta=1)
            if width == 520 and not left:
                page.evaluate("mainContent.scrollLeft = 205")
                page.wait_for_function("readerLeft === 205")

    def test_strip_large_fling_searches_both_directions_in_bounded_layout_reads(self):
        page = self.open_reader(pageDisplay=1)
        results = page.evaluate("""() => {
            const original = [currentImage, pageSlots, totalImages];
            try {
                let reads = 0, y = 0;
                totalImages = 2000;
                pageSlots = Array.from({length: totalImages}, (_, i) => {
                    const box = {top: y, bottom: y + (i % 2 ? 700 : 1200)};
                    y = box.bottom + 4;
                    return {getBoundingClientRect() { reads++; return box; }};
                });
                return [[0, 1998], [1999, 1], [9, 10], [10, 9]].map(([start, dest]) => {
                    currentImage = start;
                    const top = pageSlots[dest].getBoundingClientRect().top + 100;
                    reads = 0;
                    return [stripPageAt(top), reads];
                });
            } finally {
                [currentImage, pageSlots, totalImages] = original;
            }
        }""")
        self.assertEqual([index for index, _ in results], [1998, 1, 10, 9])
        for (_, reads), limit in zip(results, [15, 15, 3, 3]):
            self.assertLessEqual(reads, limit)

    def test_native_strip_scroll_after_a_horizontal_scrollbar_appears(self):
        page = self.open_reader(pageDisplay=1, fitMode=87)
        page.wait_for_load_state("networkidle")
        # A wide background page can introduce a classic Windows scrollbar
        # without dispatching a window resize or a new foreground commit.
        page.evaluate("""() => {
            mainContent.style.height = (mainContent.clientHeight - 16) + 'px';
            mainContent.scrollTop += pageSlots[1].getBoundingClientRect().top -
                mainContent.getBoundingClientRect().top + 25;
        }""")
        self.wait_page(page, 2)
        self.assertEqual(page.evaluate("savedPage"), 1)

    def test_delayed_scroll_cannot_cancel_a_strip_jump(self):
        page = self.open_reader(pageDisplay=1, fitMode=87)
        page.evaluate("""() => {
            readerNavigation.jump(8);
            mainContent.scrollTop = 100;
            mainContent.dispatchEvent(new Event("scroll"));
        }""")
        self.assertEqual(page.evaluate("currentImage"), 7)
        self.wait_page(page, 8)
        page.wait_for_load_state("networkidle")
        self.assertEqual(self.bookmarks, [0, 7])

    def test_seek_supersedes_pending_strip_resize(self):
        page = self.open_reader(pageDisplay=1, fitMode=87)
        page.evaluate("mainContent.scrollTop = 400")
        page.wait_for_function("mainContent.scrollTop === prevScrollPosition")
        page.set_viewport_size(dict(width=980, height=810))
        page.evaluate("readerNavigation.jump(8)")
        self.wait_page(page, 8)
        page.wait_for_load_state("networkidle")
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [7, 7])
        self.assertAlmostEqual(page.evaluate("""pageSlots[7].getBoundingClientRect().top -
                                                mainContent.getBoundingClientRect().top"""), 0, delta=1)

    def test_strip_jump_keeps_progress_in_gap_until_previous_page_is_visible(self):
        page = self.open_reader(pageDisplay=1)
        page.evaluate("readerNavigation.jump(10)")
        self.wait_page(page, 10)
        page.wait_for_function("pageSlots[8].width > 1")
        page.wait_for_load_state("networkidle")
        # Loading the preceding canvas can leave the top of the viewport in the page gap.
        page.evaluate("""() => {
            const pane = document.getElementById("mainContent");
            pane.scrollTop += pageSlots[9].getBoundingClientRect().top - pane.getBoundingClientRect().top - 2;
        }""")
        page.wait_for_function("prevScrollPosition === document.getElementById('mainContent').scrollTop")
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [9, 9])
        self.assertEqual(self.bookmarks[-1], 9)
        for delta, number in [(-80, 9), (90, 10)]:
            with page.expect_response("**/web.set_bookmark"):
                page.evaluate("dy => document.getElementById('mainContent').scrollTop += dy", delta)
            self.wait_page(page, number)
        self.assertEqual(self.bookmarks[-3:], [9, 8, 9])

    def test_rtl_spread_uses_reversed_seek_and_returns_to_original_pair(self):
        page = self.open_reader(direction=1, pageDisplay=2)
        page.mouse.click(*self.seek_point(page, 1 - 6 / 11))
        self.wait_page(page, 7)
        self.assertEqual(page.evaluate("kthoomRenderStats.displayed"), [6, 7])
        page.locator("#reader-jump-back").click()
        self.wait_page(page, 1)
        self.assertEqual(page.evaluate("kthoomRenderStats.displayed"), [0, 1])

    def test_tablet_touch_drag_cancel_and_release_without_compatibility_flip(self):
        page = self.open_reader(touch=True)
        session = page.context.new_cdp_session(page)

        def touch(kind, fraction, dy=0):
            x, y = self.seek_point(page, fraction)
            points = [] if kind == "touchEnd" else [{"x": x, "y": y + dy}]
            session.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

        touch("touchStart", .02)
        touch("touchMove", 5 / 11)
        self.wait_thumbnails(page, 5)
        touch("touchMove", 5 / 11, -150)
        touch("touchEnd", 5 / 11)
        page.locator("#reader-preview").wait_for(state="hidden")
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])
        touch("touchStart", .02)
        touch("touchMove", 7 / 11)
        touch("touchEnd", 7 / 11)
        self.wait_page(page, 8)
        page.locator("#reader-jump-back").tap()
        self.wait_page(page, 1)
        page.wait_for_load_state("networkidle")
        self.assertEqual(self.bookmarks, [0, 7, 0])

    def test_immersive_controls_stay_visible_during_drag_without_resizing(self):
        page = self.open_reader(autoFullscreen=1)
        original = page.locator("#mainContent").bounding_box()
        page.evaluate("toggleReaderControls(true)")
        page.mouse.move(*self.seek_point(page, .1))
        page.mouse.down()
        page.mouse.move(*self.seek_point(page, 6 / 11))
        self.wait_thumbnails(page, 7)
        # Outlast the reader's normal 2.4 s auto-hide timer while holding still.
        page.wait_for_timeout(2650)
        self.assertTrue(page.locator("#titlebar.controls-visible").count())
        self.assertTrue(page.locator("#reader-preview").is_visible())
        self.assertEqual(page.locator("#mainContent").bounding_box(), original)
        page.mouse.up()
        self.wait_page(page, 7)

    def test_touch_reveal_and_outside_dismiss_do_not_flip_the_page(self):
        page = self.open_reader(touch=True)
        page.set_viewport_size({"width": 1032, "height": 1376})
        page.evaluate("toggleReaderControls(false)")
        page.touchscreen.tap(*self.seek_point(page, .75))
        page.locator("#titlebar.controls-visible").wait_for()
        page.mouse.move(*self.seek_point(page, .5))
        page.mouse.down()
        self.wait_thumbnails(page, 5)
        page.keyboard.press("Escape")
        page.mouse.up()
        page.locator("#reader-page").tap()
        page.locator("#reader-page-input").fill("11")
        page.touchscreen.tap(800, 550)
        page.locator("#reader-preview").wait_for(state="hidden")
        page.wait_for_load_state("networkidle")
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])
        self.assertEqual(self.bookmarks, [0])

    def test_older_commit_does_not_discard_a_new_drag(self):
        page = self.open_reader()
        page.evaluate("""() => {
            window.delayed = pageQueue.request;
            pageQueue.request = () => {};
            readerNavigation.jump(5);
        }""")
        point = self.seek_point(page, 9 / 11)
        page.mouse.move(*point)
        page.mouse.down()
        page.evaluate("pageQueue.request = window.delayed; pageQueue.request()")
        self.wait_page(page, 5)
        self.wait_thumbnails(page, 7)
        self.assertEqual(self.seek_point(page, 9 / 11), point)
        page.mouse.up()
        self.wait_page(page, 10)
        page.keyboard.press("Backspace")
        self.wait_page(page, 5)

    def test_missing_manifest_does_not_fetch_originals_until_release(self):
        page = self.open_reader()
        page.wait_for_load_state("networkidle")
        page.route("**/web.reader_thumbnails", lambda route: route.fulfill(status=404))
        self.requests.clear()
        with page.expect_response("**/web.reader_thumbnails") as response:
            page.mouse.move(*self.seek_point(page, 8 / 11))
        self.assertEqual(response.value.status, 404)
        page.mouse.down()
        page.wait_for_load_state("networkidle")
        self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])
        self.assertFalse([req for req in self.requests if req.path in ("/web.serve_book", "/web.toggle_read")])
        page.mouse.up()
        self.wait_page(page, 9)

    def test_keyboard_range_arrows_preview_until_enter(self):
        page = self.open_reader()
        seek = page.locator("#reader-seek")
        seek.focus()
        for key, number in (("ArrowRight", 2), ("ArrowRight", 3), ("ArrowLeft", 2)):
            page.keyboard.press(key)
            self.assertEqual(seek.input_value(), str(number))
            self.assertEqual(page.evaluate("[currentImage, savedPage]"), [0, 0])
        self.wait_thumbnails(page, 1)
        page.keyboard.press("Enter")
        self.wait_page(page, 2)
        page.locator("#reader-preview").wait_for(state="hidden")
        page.locator("#reader-jump-back").click()
        self.wait_page(page, 1)

    def test_superseded_toc_jumps_return_only_to_last_displayed_page(self):
        page = self.open_reader()
        page.keyboard.press("ArrowRight")
        self.wait_page(page, 2)
        page.locator("#slider").click()
        # Issue all four requests in one task, before another frame can commit.
        page.evaluate("""() => {
            for (const n of [10, 4, 12, 7]) {
                document.querySelector('#thumbnails a[data-page="' + n + '"]').click();
            }
        }""")
        self.wait_page(page, 7)
        if page.locator("#sidebar.open").count():
            page.locator("#slider").click()
        back = page.locator("#reader-jump-back")
        back.click()
        self.wait_page(page, 2)
        back.wait_for(state="hidden")
        page.wait_for_load_state("networkidle")
        self.assertEqual(self.bookmarks, [0, 1, 6, 1])
        self.assertFalse(any(req.path == "/web.toggle_read" for req in self.requests))
