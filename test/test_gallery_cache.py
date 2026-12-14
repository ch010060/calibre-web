"""Isolated gallery cache regressions. No live library, image tools or login needed."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from zipfile import ZipFile

from flask import Flask, has_request_context

import cps
from cps import content_thumbs as thumbs, fs, usermanagement

# Importing the routes initializes the Drive mapping, even when Drive is disabled.
with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import web


class GalleryCacheTest(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.archive = Path(root.name) / "sample.cbz"
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("1.avif", b"original")
        self.app = Flask(__name__)
        self.app.add_url_rule("/<int:page>", defaults={"book_id": 17}, view_func=web.page_thumb)
        self.db = Mock()
        self.db.get_filtered_book.return_value = SimpleNamespace(
            id=17, path="", data=[SimpleNamespace(format="CBZ", name="sample")])
        cfg = SimpleNamespace(config_content_thumbs_enabled=True, config_calibre_dir=root.name, config_anonbrowse=1)
        for obj, name, value in [(fs.FileSystem, "_cache_dir", root.name), (web, "config", cfg),
                                 (usermanagement, "config", cfg), (web, "calibre_db", self.db),
                                 (thumbs, "_previews", OrderedDict())]:
            override = patch.object(obj, name, value)
            override.start()
            self.addCleanup(override.stop)

    def get(self, width=512):
        with self.app.test_client().get("/1?w={}".format(width)) as response:
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.cache_control.private)
            return response.data, response.mimetype

    @skipUnless(web.gevent, "gevent is optional")
    def test_gevent_conversion_runs_outside_the_request_context(self):
        contexts = []

        def convert(raw, width, avif):
            contexts.append(has_request_context())
            return b"converted"

        with patch.object(web, "magick_thumbnail", convert):
            jobs = [web.gevent.spawn(self.get) for _ in range(4)]
            self.assertEqual([job.get(timeout=5) for job in jobs], [(b"converted", "image/webp")] * 4)
            self.assertEqual(contexts, [False])

    def test_parallel_previews_share_one_conversion_and_recheck_permissions(self):
        with patch.object(web, "magick_thumbnail", return_value=b"preview") as convert:
            with ThreadPoolExecutor(4) as executor:
                results = list(executor.map(self.get, [512] * 8))
            self.assertEqual(results, [(b"preview", "image/webp")] * 8)
            convert.assert_called_once_with(b"original", 512, avif=True)
            with patch.object(web, "_open_comic_archive", side_effect=AssertionError):
                self.assertEqual(self.get(), results[0])
            self.db.get_filtered_book.return_value = None
            self.assertEqual(self.app.test_client().get("/1?w=512").status_code, 404)
        self.assertFalse(list(self.archive.parent.rglob("*.webp")))
        self.assertFalse(list(self.archive.parent.rglob("*.avif")))

    def test_preview_revision_and_size_limits(self):
        with patch.object(web, "magick_thumbnail", side_effect=lambda raw, *a, **kw: raw + b"-preview"):
            self.assertEqual(self.get()[0], b"original-preview")
            with ZipFile(self.archive, "w") as archive:
                archive.writestr("1.avif", b"updated-page")
            self.assertEqual(self.get()[0], b"updated-page-preview")
        with patch.object(thumbs, "_PREVIEW_COUNT", 2):
            for i in range(2):
                thumbs.remember_preview(i, b"ok", "image/webp")
            self.assertIsNotNone(thumbs.cached_preview(0))
            thumbs.remember_preview(2, b"new", "image/webp")
            self.assertIsNone(thumbs.cached_preview(1))
            thumbs.remember_preview(3, b"x" * (thumbs._PREVIEW_MAX_BYTES + 1), "image/webp")
            self.assertIsNone(thumbs.cached_preview(3))
            self.assertIsNotNone(thumbs.cached_preview(0))

    def test_persistent_thumbnails_and_previous_previews_skip_archive(self):
        with patch.object(web, "magick_thumbnail", return_value=b"grid") as convert:
            with ThreadPoolExecutor(4) as executor:
                self.assertEqual(list(executor.map(self.get, [160] * 4)), [(b"grid", "image/webp")] * 4)
            convert.assert_called_once()
        path = thumbs.content_cache_file_path(fs.FileSystem(), 17, thumbs.content_thumb_key(17, 1, 512, "avif"))
        Path(path).write_bytes(b"existing")
        with patch.object(web, "_open_comic_archive", side_effect=AssertionError):
            self.assertEqual(self.get(160), (b"grid", "image/webp"))
            self.assertEqual(self.get(), (b"existing", "image/webp"))

    def test_read_only_cache_and_encoder_failure_do_not_poison_retries(self):
        with patch.object(web, "magick_thumbnail", return_value=b"resized"):
            with patch.object(fs.FileSystem, "get_cache_dir", side_effect=PermissionError):
                self.assertEqual(self.get(160), (b"resized", "image/webp"))
            with patch.object(web, "publish_thumbnail", side_effect=PermissionError):
                self.assertEqual(self.get(160), (b"resized", "image/webp"))
        with patch.object(web, "current_user", Mock()) as user, \
                patch.object(web, "magick_thumbnail", side_effect=[FileNotFoundError(), FileNotFoundError(), b"retry"]):
            user.role_viewer.return_value = False
            self.assertEqual(self.app.test_client().get("/1?w=512").status_code, 403)
            user.role_viewer.return_value = True
            self.assertEqual(self.get(), (b"original", "image/avif"))
            self.db.get_filtered_book.assert_called_with(17)
            self.assertEqual(self.get(), (b"retry", "image/webp"))
        self.assertEqual(self.app.test_client().get("/2?w=512").status_code, 404)

    def test_failed_resize_reuses_extraction_only_after_original_access_checks(self):
        extract = Mock(return_value=b"original")
        book = self.db.get_filtered_book.return_value
        with patch.object(web, "current_user", Mock()) as user, \
                patch.object(web, "_open_comic_archive", return_value=(["1.avif"], extract)) as opened, \
                patch.object(web, "magick_thumbnail", side_effect=FileNotFoundError):
            user.role_viewer.return_value = True
            with self.app.test_client().get("/1?w=512") as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, b"original")
                self.assertEqual(response.mimetype, "image/avif")
                self.assertTrue(response.cache_control.private)
                self.assertEqual(response.cache_control.max_age, 3600)
            opened.assert_called_once_with(book, "cbz")
            extract.assert_called_once_with(0)
            self.db.get_filtered_book.side_effect = [book, None]
            self.assertEqual(self.app.test_client().get("/1?w=512").status_code, 404)

    def test_reader_thumbnails_use_current_archive_cache_without_converting(self):
        self.app.add_url_rule("/toc/<book_format>", defaults={"book_id": 17}, view_func=web.reader_thumbnails)
        client = self.app.test_client()
        with patch.object(web, "current_user", Mock()) as user, \
                patch.object(web, "magick_thumbnail", side_effect=AssertionError):
            user.role_viewer.return_value = True
            response = client.get("/toc/cbz")
            self.assertTrue(response.cache_control.no_store)
            self.assertEqual(response.json["names"], ["1.avif"])
            url = "/toc/cbz?page=1&v=" + response.json["revision"]
            with patch.object(web, "_open_comic_archive", side_effect=AssertionError):
                self.assertEqual(client.get(url).status_code, 204)
                key = thumbs.content_thumb_key(17, 1, 160, "avif")
                Path(thumbs.content_cache_file_path(fs.FileSystem(), 17, key)).write_bytes(b"cached")
                with client.get(url) as cached:
                    self.assertEqual(cached.data, b"cached")
                    self.assertEqual(cached.mimetype, "image/webp")
                    self.assertTrue(cached.cache_control.private)
                self.assertEqual(client.get("/toc/cbz?page=1&v=old").status_code, 404)
                self.assertEqual(client.get("/toc/cbr").status_code, 404)
                with patch.object(web.config, "config_content_thumbs_enabled", False):
                    self.assertEqual(client.get(url).status_code, 404)
                user.role_viewer.return_value = False
                self.assertEqual(client.get(url).status_code, 403)
                user.role_viewer.return_value = True
                self.db.get_filtered_book.return_value = None
                self.assertEqual(client.get(url).status_code, 404)
