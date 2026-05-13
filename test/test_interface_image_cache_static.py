import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER = REPO_ROOT / "cps" / "helper.py"
WEB = REPO_ROOT / "cps" / "web.py"
APP_INIT = REPO_ROOT / "cps" / "__init__.py"
DETAIL = REPO_ROOT / "cps" / "templates" / "detail.html"
DETAILS_JS = REPO_ROOT / "cps" / "static" / "js" / "details.js"


class InterfaceImageCacheStaticTest(unittest.TestCase):
    def test_content_thumbnail_cache_is_checked_before_archive_extraction(self):
        source = WEB.read_text(encoding="utf-8")
        route_start = source.index("def page_thumb")
        raw_extract = source.index("raw = extract(page-1)", route_start)
        cache_hit = source.index("if os.path.isfile(path):", route_start)

        self.assertLess(cache_hit, raw_extract)
        self.assertIn("send_cached_image_from_directory", source[route_start:raw_extract])

    def test_avif_content_thumbnails_prefer_resized_webp_cache(self):
        source = WEB.read_text(encoding="utf-8")

        self.assertIn("def _create_avif_content_thumbnail", source)
        self.assertIn("shutil.which('magick')", source)
        self.assertIn("content_b{book_id}_p{page}_w{thumb_width}.webp", source)
        self.assertIn("mimetype='image/webp'", source)

    def test_cached_image_responses_use_private_immutable_cache_header(self):
        source = HELPER.read_text(encoding="utf-8")

        self.assertIn("IMAGE_CACHE_CONTROL = 'private, max-age=2592000, immutable'", source)
        self.assertIn("response.headers['Cache-Control'] = IMAGE_CACHE_CONTROL", source)

    def test_static_cache_busting_is_enabled_outside_debug_mode(self):
        source = APP_INIT.read_text(encoding="utf-8")
        init_call = source.index("cache_buster.init_cache_busting(app)")

        self.assertNotIn("FLASK_DEBUG", source[max(0, init_call - 120):init_call])

    def test_versioned_static_files_use_public_immutable_cache_header(self):
        source = WEB.read_text(encoding="utf-8")

        self.assertIn("STATIC_CACHE_CONTROL = 'public, max-age=31536000, immutable'", source)
        self.assertIn('request.endpoint == "static"', source)
        self.assertIn("request.args.get('q')", source)
        self.assertIn("resp.headers['Cache-Control'] = STATIC_CACHE_CONTROL", source)

    def test_detail_page_uses_thumbnail_for_initial_cover_and_original_for_zoom(self):
        detail = DETAIL.read_text(encoding="utf-8")
        details_js = DETAILS_JS.read_text(encoding="utf-8")

        self.assertIn("resolution='lg'", detail)
        self.assertIn("data-original-src", detail)
        self.assertIn("resolution='og'", detail)
        self.assertIn("cover.getAttribute('data-original-src') || cover.getAttribute('src')", details_js)

    def test_cover_route_can_fill_missing_thumbnail_cache_on_demand(self):
        source = HELPER.read_text(encoding="utf-8")

        self.assertIn("def create_missing_book_cover_thumbnail", source)
        self.assertIn("config.schedule_generate_book_covers", source)
        self.assertIn("TaskGenerateCoverThumbnails(book.id)", source)


if __name__ == "__main__":
    unittest.main()
