"""Private, read-only reading queues and NF transfer from the finish panel."""
import unittest
from unittest.mock import patch

from sqlalchemy import event, text

if __package__:
    from . import test_library_progress as progress, test_nf5_gallery as gallery, test_page_favorites as favorites
else:
    import test_library_progress as progress
    import test_nf5_gallery as gallery
    import test_page_favorites as favorites

from cps import calibre_db, db, reader_preferences, ub, web


class ReadingQueueTest(unittest.TestCase):
    def setUp(self):
        fixture = favorites.PageFavoritesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.client = fixture.client
        session = self.session = fixture.session
        session.execute(text("ATTACH ':memory:' AS calibre"))
        db.Base.metadata.create_all(session.connection())
        progress.Pages.__table__.create(session.connection())
        session.add(db.CustomColumns(id=8, label="pages", datatype="int", mark_for_delete=False))
        session.add(progress.Pages(book=1, value=2))
        for key in range(1, 151):
            session.execute(db.Books.__table__.insert(), dict(
                id=key, uuid=str(key), title=str(key), path="", author_sort="A", sort="A", series_index=1))
            session.execute(db.Data.__table__.insert(), dict(
                book=key, format="PDF" if key == 3 else "CBZ", name="demo", uncompressed_size=1))
        session.commit()
        app = self.client.application
        app.add_url_rule("/next", "web.reader_next", web.reader_next)
        app.add_url_rule("/cover/<int:book_id>/<resolution>", "web.get_cover", web.get_cover)
        app.add_url_rule("/book/<int:book_id>", "web.show_book", web.show_book)
        app.add_url_rule("/read/<int:book_id>/<book_format>", "web.read_book", web.read_book)
        app.add_url_rule("/original/<int:book_id>/<int:page>", "web.page_original", web.page_original)
        web.config.config_content_thumbs_enabled = True
        web.config.config_use_google_drive = False
        for override in (patch.object(calibre_db, "session", session),
                         patch.object(calibre_db, "common_filters", lambda: db.Books.id != 2),
                         patch.dict(db.cc_classes, {8: progress.Pages}),
                         patch.object(reader_preferences, "bootstrap", return_value={"settings": {"prefetch": 5}})):
            override.start()
            self.addCleanup(override.stop)

    def test_batch_keeps_order_filters_inaccessible_and_never_opens_the_reader(self):
        queries = []
        event.listen(self.session.bind, "before_cursor_execute", lambda *args: queries.append(args[2]))
        ids = ",".join(map(str, range(150, 0, -1)))
        with patch.object(web.WorkerThread, "add", side_effect=AssertionError), \
                patch.object(web, "_open_comic_archive", side_effect=AssertionError), \
                patch.object(web, "archive_version", wraps=web.archive_version) as revision:
            response = self.client.get("/next?account=1&next=1&ids=" + ids)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.private and response.cache_control.no_store)
        self.assertLessEqual(len(queries), 7)
        revision.assert_called_once()
        items = response.json["items"]
        self.assertEqual([row["id"] for row in items], list(range(150, 3, -1)) + [1])
        self.assertTrue(all(row["warm"] is None for row in items[:-1]))
        self.assertEqual(items[-1]["read"], "/read/1/cbz")
        self.assertEqual(items[-1]["gallery"], "/book/1")
        self.assertEqual(items[-1]["warm"]["count"], 2)
        self.assertEqual(items[-1]["warm"]["original"], "/original/1/1")
        for model in (ub.Bookmark, ub.ComicHistory, ub.ReadingActivity):
            self.assertFalse(self.session.query(model).first())

    def test_bounds_permissions_and_bookmark(self):
        url = "/next?account=1&next=1&ids=1"
        for uid in (0, 2, 3):
            self.assertEqual(self.client.get(url, headers={"X-Account": str(uid)}).status_code, 403)
        for bad in ("0", "-1", "3,,5", "9" * 26, "1," * 150 + "1"):
            self.assertEqual(self.client.get("/next?account=1&ids=" + bad).status_code, 400)
        self.session.add(ub.Bookmark(user_id=1, book_id=1, format="CBZ", bookmark_key="1"))
        self.session.commit()
        self.assertIsNone(self.client.get(url).json["items"][0]["warm"])

    @unittest.skipUnless(gallery.reader.sync_playwright, "Browser checks require Playwright")
    def test_finish_panel_uses_existing_nf_window_and_reuses_zip_entries(self):
        warm = gallery.GalleryWarmTest()
        warm.setUp()
        self.addCleanup(warm.doCleanups)
        page = warm.start()
        page.goto(warm.url + "?count=0")
        page.evaluate("""(revision) => {
            window.calibre = {readerPreferences:{account:7}};
            Object.defineProperties(navigator, {
                platform: {value:"MacIntel"}, maxTouchPoints: {value:5},
                connection: {value:{effectiveType:"4g", downlink:2}}
            });
            window.plan = {book:"17", account:7, revision, original:"/original/1", count:5};
            window.prefetch = (patch, cancel) => {
                const controller = new AbortController();
                const result = ComicPrefetch.next({...plan, ...patch}, controller.signal);
                if (cancel) controller.abort();
                return result;
            };
        }""", warm.revision)
        self.assertFalse(page.evaluate("prefetch({}, true)"))
        self.assertFalse(page.evaluate("prefetch({account:9})"))
        self.assertFalse(page.evaluate("prefetch({count:0})"))
        self.assertEqual(warm.access, [])
        self.assertTrue(page.evaluate("prefetch({})"))
        self.assertEqual(warm.access, [(f"/original/{n}", None) for n in range(1, 6)])
        self.assertEqual(warm.saves, [])
        page.locator("a").first.click()
        page.wait_for_function("window.__kthoomRenderStats?.committedPage === 0")
        self.assertTrue(any(r and r.startswith("bytes=-") for _, r in warm.access))
        self.assertFalse(any(r and not r.startswith("bytes=-") for _, r in warm.access))
