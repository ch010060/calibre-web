"""Exercise thumbnail swaps using only the synthetic gallery fixture."""
import unittest

if __package__:
    from . import test_detail_page_favorites as favorites
    from . import test_gallery_toolbar as gallery
else:
    import test_detail_page_favorites as favorites
    import test_gallery_toolbar as gallery


@unittest.skipUnless(gallery.sync_playwright, "Browser probes need Playwright")
class GalleryBatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gallery.GalleryToolbarTest.setUpClass.__func__(cls)

    def test_only_latest_batch_is_revealed_after_first_row_decodes(self):
        page = gallery.GalleryToolbarTest.gallery(self, thumbnails=True, pages=90)
        result = page.evaluate("""async () => {
            const grid = document.querySelector('#thumbs-grid');
            const first = () => Number(grid.querySelector('a').dataset.page);
            const next = document.querySelector('#thumbs-next');
            const requests = [];
            HTMLImageElement.prototype.decode = function() {
                return new Promise(done => requests.push({img: this, done}));
            };
            next.click();
            const stale = requests.splice(0);
            next.click();
            const busy = grid.getAttribute('aria-busy');
            const flush = () => new Promise(resolve => queueMicrotask(resolve));
            stale.forEach(r => r.done());
            requests.slice(0, -1).forEach(r => r.done());
            await flush();
            const before = first();
            requests.at(-1).done();
            await flush();
            return {before, busy, after: first(), row: requests.length,
                    reused: requests.every(r => grid.contains(r.img)),
                    focused: document.activeElement === grid.querySelector('a'),
                    finished: !grid.hasAttribute('aria-busy')};
        }""")
        self.assertEqual(result, dict(before=1, busy="true", after=57, row=7, reused=True,
                                      focused=True, finished=True))
        self.assertFalse(self.errors)

    def test_timeout_allows_navigation_and_previous_cancels_pending_next(self):
        page = gallery.GalleryToolbarTest.gallery(self, thumbnails=True, pages=32)
        page.evaluate("""() => {
            HTMLImageElement.prototype.decode = () => new Promise(() => {});
            document.querySelector('#thumbs-next').click();
            document.querySelector('#thumbs-prev').click();
        }""")
        self.assertIsNone(page.locator('#thumbs-grid').get_attribute("aria-busy"))
        self.assertTrue(page.locator("#thumbs-prev").is_disabled())
        page.locator("#thumbs-next").tap()
        page.locator("#thumbs-grid a[data-page='29']").wait_for(timeout=1000)
        self.assertTrue(page.locator("#thumbs-next").is_disabled())
        self.assertFalse(self.errors)

    def test_favorite_filter_supersedes_a_pending_batch(self):
        page = favorites.DetailPageFavoritesTest.open_gallery(self)
        page.evaluate("""async () => {
            const held = [];
            HTMLImageElement.prototype.decode = () => new Promise(done => held.push(done));
            document.querySelector('#thumbs-next').click();
            document.querySelector('#favorite-pages [role=group] button:last-child').click();
            held.forEach(done => done());
        }""")
        self.assertEqual(page.locator(".thumb-page-number").all_text_contents(), ["3", "31"])
        self.assertEqual(page.locator(".wide-page a").get_attribute("href"), "/web.read_book/cbz?favorite=131")
        self.assertIsNone(page.locator('#thumbs-grid').get_attribute("aria-busy"))
