import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER = REPO_ROOT / "cps" / "helper.py"
WEB = REPO_ROOT / "cps" / "web.py"
DB = REPO_ROOT / "cps" / "db.py"
APP_INIT = REPO_ROOT / "cps" / "__init__.py"
DETAIL = REPO_ROOT / "cps" / "templates" / "detail.html"
DETAILS_JS = REPO_ROOT / "cps" / "static" / "js" / "details.js"
ADMIN = REPO_ROOT / "cps" / "admin.py"
ADMIN_HTML = REPO_ROOT / "cps" / "templates" / "admin.html"
MAIN_JS = REPO_ROOT / "cps" / "static" / "js" / "main.js"
IMAGE = REPO_ROOT / "cps" / "templates" / "image.html"
LAYOUT = REPO_ROOT / "cps" / "templates" / "layout.html"
INDEX = REPO_ROOT / "cps" / "templates" / "index.html"


class InterfaceImageCacheStaticTest(unittest.TestCase):
    def test_content_thumbnail_cache_is_checked_before_archive_extraction(self):
        source = WEB.read_text(encoding="utf-8")
        renderer = source.index("def _render_content_thumbnail")
        raw_extract = source.index("raw = extract(page - 1)", renderer)
        cache_hit = source.index("existing_content_cache", renderer)

        self.assertLess(cache_hit, raw_extract)
        self.assertIn("cached_preview(preview)", source[renderer:raw_extract])
        self.assertIn("return cached.read()", source[renderer:raw_extract])

    def test_content_thumbnail_cache_hit_returns_before_archive_open(self):
        source = WEB.read_text(encoding="utf-8")
        route_start = source.index("def page_thumb")
        archive_open = source.index("_open_comic_archive", route_start)
        early_cache_hit = source.index("_send_cached_content_thumbnail_if_available", route_start)

        self.assertLess(early_cache_hit, archive_open)

    def test_page_count_uses_cached_count_before_archive_open(self):
        source = WEB.read_text(encoding="utf-8")
        route_start = source.index("def page_count")
        archive_open = source.index("_open_comic_archive", route_start)
        cache_read = source.index("read_cached_page_count", route_start)
        cache_write = source.index("write_cached_page_count", route_start)

        self.assertLess(cache_read, archive_open)
        self.assertGreater(cache_write, archive_open)

    def test_detail_page_embeds_cached_content_page_count(self):
        detail = DETAIL.read_text(encoding="utf-8")
        jinjia = (REPO_ROOT / "cps" / "jinjia.py").read_text(encoding="utf-8")

        self.assertEqual(detail.count("entry|content_page_count"), 1)
        self.assertIn('data-page-count="{{ cached_pages }}"', detail)
        self.assertIn("var cachedTotal = parseInt", detail)
        self.assertIn("if (cachedTotal > 0)", detail)
        self.assertIn("@jinjia.app_template_filter('content_page_count')", jinjia)
        self.assertIn("read_cached_page_count", jinjia)

    def test_avif_content_thumbnails_prefer_resized_webp_cache(self):
        source = WEB.read_text(encoding="utf-8")

        helper = (REPO_ROOT / "cps" / "content_thumbs.py").read_text(encoding="utf-8")
        self.assertIn("magick_thumbnail(raw, width, avif=True), 'image/webp'", source)
        self.assertIn("shutil.which('magick')", helper)
        self.assertIn("content_thumb_key(book_id, page, thumb_width, ext)", source)
        self.assertIn("'webp:-' if avif", helper)

    def test_content_thumbnail_keys_use_distributed_prefix_with_legacy_fallback(self):
        source = WEB.read_text(encoding="utf-8")
        helper_source = (REPO_ROOT / "cps" / "content_thumbs.py").read_text(encoding="utf-8")

        self.assertIn("base, 'books'", helper_source)
        self.assertIn("'{:03d}'.format(book_id // 1000)", helper_source)
        self.assertIn("existing_content_cache", source)
        self.assertIn("legacy_content_thumb_key", source)
        self.assertIn("legacy_content_original_key", source)

    def test_cached_image_responses_use_private_immutable_cache_header(self):
        source = HELPER.read_text(encoding="utf-8")

        self.assertIn("IMAGE_CACHE_CONTROL = 'private, max-age=2592000, immutable'", source)
        self.assertIn("response.headers['Cache-Control'] = IMAGE_CACHE_CONTROL", source)

    def test_static_cache_busting_is_enabled_outside_debug_mode(self):
        source = APP_INIT.read_text(encoding="utf-8")
        init_call = source.index("cache_buster.init_cache_busting(app)")

        self.assertNotIn("FLASK_DEBUG", source[max(0, init_call - 120):init_call])

    def test_public_assets_skip_session_writes_but_covers_still_vary_by_cookie(self):
        import cps
        from flask import Flask, session

        site = Flask(__name__, static_folder=str(REPO_ROOT / "cps" / "static"))
        site.config.update(SECRET_KEY="fixture", PASSKEY_ORIGIN="https://library.test")
        site.session_interface = cps.app.session_interface
        site.add_url_rule("/sw.js", "web.service_worker", lambda: site.send_static_file("sw.js"))
        site.add_url_rule("/cover/1/md", "web.get_cover", lambda: ("private", {"Cache-Control": "private"}))

        @site.before_request
        def mark_session():
            session["test"] = True

        for origin in ("http://library.test", "https://library.test"):
            client = site.test_client()
            for path in ("/static/css/language-badges.css", "/sw.js"):
                response = client.get(path, base_url=origin)
                self.addCleanup(response.close)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("Cookie", response.vary)
                self.assertNotIn("Set-Cookie", response.headers)
            cover = client.get("/cover/1/md?c=7", base_url=origin)
            self.assertIn("Cookie", cover.vary)
            self.assertTrue(cover.cache_control.private)
            self.assertIn("Set-Cookie", cover.headers)

    def test_session_is_not_rewritten_on_every_request(self):
        source = ADMIN.read_text(encoding="utf-8")

        self.assertIn("if current_user.is_authenticated and not login_fresh():", source)

    def test_caliblur_content_fade_in_is_disabled(self):
        override = (REPO_ROOT / "cps" / "static" / "css" / "caliBlur_override.css").read_text(encoding="utf-8")
        rule_start = override.index("body.blur .row-fluid .col-sm-10 {")

        self.assertIn("animation: none;", override[rule_start:rule_start + 120])

    def test_caliblur_body_class_is_rendered_server_side(self):
        layout = LAYOUT.read_text(encoding="utf-8")

        self.assertIn("{% if g.current_theme == 1 %} blur{% endif %}", layout)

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

    def test_list_cover_macro_defaults_to_small_thumbnail_only(self):
        image = IMAGE.read_text(encoding="utf-8")

        self.assertIn("{% macro book_cover(book, alt=None, responsive=False, defer=False) -%}", image)
        self.assertIn("resolution='sm'", image)
        self.assertIn("{% if responsive -%}", image)
        self.assertIn("book|get_cover_srcset", image)
        self.assertIn('fetchpriority="low"', image)

    def test_hidden_list_covers_are_deferred_until_list_view_is_opened(self):
        image = IMAGE.read_text(encoding="utf-8")
        layout = LAYOUT.read_text(encoding="utf-8")
        index = INDEX.read_text(encoding="utf-8")

        self.assertIn('data-src="{{ src }}"', image)
        self.assertIn("function hydrateDeferredTemplate", layout)
        self.assertIn('hydrateDeferredImages("#row-list")', layout)
        self.assertIn('hydrateDeferredTemplate("#row-list")', layout)
        self.assertIn("img[data-src]", layout)
        self.assertIn("image.book_cover(entry.Books, defer=True)", index)
        self.assertIn('<template id="row-list-template">', index)

    def test_book_list_queries_eager_load_template_relationships_and_batch_author_ordering(self):
        db_source = DB.read_text(encoding="utf-8")

        self.assertIn("selectinload(Books.authors)", db_source)
        self.assertIn("selectinload(Books.series)", db_source)
        self.assertIn("selectinload(Books.ratings)", db_source)
        self.assertIn("selectinload(Books.data)", db_source)
        # Reordering the already-loaded links must not require any SQL.
        from types import SimpleNamespace
        from cps import db

        library = db.CalibreDB()
        library.session = None
        rows = [SimpleNamespace(author_sort="B & A", authors=[SimpleNamespace(sort=s) for s in "AB"])
                for _ in range(60)]
        library.order_authors(rows, list_return=True)
        for row in rows:
            self.assertEqual([author.sort for author in row.ordered_authors], ["B", "A"])

    def test_detail_content_thumbnails_prioritize_initial_visible_batch(self):
        detail = DETAIL.read_text(encoding="utf-8")

        self.assertIn("var eagerCount = grid.galleryPages && grid.galleryPages.layout ? 0 : 8;", detail)
        self.assertIn("if (!index) image.fetchPriority = 'high';", detail)
        self.assertIn("img.fetchPriority = 'high';", detail)
        self.assertNotIn("[thumbs]", detail)

    def test_cover_route_can_fill_missing_thumbnail_cache_on_demand(self):
        source = HELPER.read_text(encoding="utf-8")

        self.assertIn("def create_missing_book_cover_thumbnail", source)
        self.assertIn("config.schedule_generate_book_covers", source)
        self.assertIn("ensure_cover_thumbnail(ub.session, fs.FileSystem(), book, resolution)", source)

    def test_admin_can_trigger_content_thumbnail_cache_migration_task(self):
        admin = ADMIN.read_text(encoding="utf-8")
        helper = HELPER.read_text(encoding="utf-8")
        admin_html = ADMIN_HTML.read_text(encoding="utf-8")
        main_js = MAIN_JS.read_text(encoding="utf-8")

        self.assertIn('"/ajax/migrateContentThumbnailCache"', admin)
        self.assertIn("helper.migrate_content_thumbnail_cache()", admin)
        self.assertIn("TaskMigrateContentThumbnailCache", helper)
        self.assertIn("library_maintenance.html", admin_html)
        panel = (ADMIN_HTML.parent / "library_maintenance.html").read_text(encoding="utf-8")
        self.assertIn('data-job="migrate"', panel)
        self.assertNotIn("/ajax/migrateContentThumbnailCache", main_js)


if __name__ == "__main__":
    unittest.main()
