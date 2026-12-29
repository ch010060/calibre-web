"""External replacements must invalidate every view of the same book."""
import os
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from zipfile import BadZipFile, ZipFile

from flask import Flask
from PIL import Image

import cps
from cps import content_thumbs as thumbs, fs, usermanagement

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import web
    from cps.tasks import thumbnail


class _ArchiveFixture(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "comic.cbz"
        self.book = SimpleNamespace(id=17, path="", data=[SimpleNamespace(format="CBZ", name="comic")])
        config = SimpleNamespace(config_content_thumbs_enabled=True, config_calibre_dir=str(self.root),
                                 config_anonbrowse=1)
        db = Mock()
        db.get_filtered_book.return_value = self.book
        user = Mock()
        user.role_viewer.return_value = True
        for obj, attr, value in [(fs.FileSystem, "_cache_dir", str(self.root / "cache")),
                                 (web, "config", config), (thumbnail, "config", config),
                                 (usermanagement, "config", config), (web, "current_user", user),
                                 (web, "calibre_db", db)]:
            override = patch.object(obj, attr, value)
            override.start()
            self.addCleanup(override.stop)
        app = Flask(__name__)
        app.add_url_rule("/count", defaults={"book_id": 17}, view_func=web.page_count)
        app.add_url_rule("/toc", defaults={"book_id": 17, "book_format": "cbz"}, view_func=web.reader_thumbnails)
        app.add_url_rule("/thumb/<int:page>", defaults={"book_id": 17}, view_func=web.page_thumb)
        app.add_url_rule("/original/<int:page>", defaults={"book_id": 17}, view_func=web.page_original)
        app.add_url_rule("/reader/<int:page>", defaults={"book_id": 17, "book_format": "cbz"},
                         view_func=web.get_comic_book)
        self.client = app.test_client()
        self.task = thumbnail.TaskGenerateContentThumbnails()
        self.folder = Path(thumbs.content_book_dir(self.task.cache, 17))

    def replace(self, colors, inplace=False):
        # Uncompressed PNGs keep byte length constant even for a changed image.
        target = self.path if inplace else self.path.with_suffix(".incoming")
        images = []
        with ZipFile(target, "w") as z:
            for number, color in enumerate(colors):
                out = BytesIO()
                Image.new("RGB", (80, 120), color).save(out, "PNG", compress_level=0)
                images.append(out.getvalue())
                z.writestr(str(number) + ".png", images[-1])
        os.utime(target, (1000, 1000))
        if not inplace:
            target.replace(self.path)
        return images

    def generate(self):
        return self.task.create_book_content_thumbnails(self.book)

    def color(self, width):
        with self.client.get("/thumb/1?w={}".format(width)) as response:
            self.assertEqual(response.status_code, 200)
            with Image.open(BytesIO(response.data)) as image:
                return image.getpixel((0, 0))


class ArchiveReplacementTest(_ArchiveFixture):
    def test_gallery_retry_revalidates_account_access_and_archive(self):
        self.replace(["red"])
        web.current_user.id = 17
        revision = web.archive_version(self.path)
        url = f"/thumb/1?w=160&retry=1&c={revision}-{web.PAGE_ORDER_VERSION}&account="
        self.assertEqual(self.client.get(url + "23").status_code, 404)
        web.calibre_db.get_filtered_book.assert_not_called()
        self.assertEqual(self.client.get("/thumb/1?w=160&retry=1&account=17").status_code, 404)
        with self.client.get(url + "17") as response:
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.cache_control.private)
        # Older clients omit the account field. Guest browsing uses its own user ID.
        web.current_user.is_anonymous = True
        web.current_user.id = 23
        with self.client.get("/thumb/1?w=160&retry=1") as response:
            self.assertEqual(response.status_code, 200)
        with self.client.get(url + "23") as response:
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(url + "17").status_code, 404)
        web.current_user.id = 17
        web.current_user.is_anonymous = False
        with patch.object(web.calibre_db, "get_filtered_book", return_value=None):
            self.assertEqual(self.client.get(url + "17").status_code, 404)
        with patch.object(web, "archive_version", side_effect=[revision, "changed"]):
            self.assertEqual(self.client.get(url + "17").status_code, 404)
        self.replace(["blue"])
        self.assertEqual(self.client.get(url + "17").status_code, 404)
        self.assertGreater(self.color(160)[2], 240)

    def test_same_length_same_mtime_in_place_and_atomic_replacement(self):
        self.replace(["red"])
        size = self.path.stat().st_size
        self.assertEqual(self.generate(), (1, 0, 0))
        self.assertGreater(self.color(512)[0], 240)
        for inplace, color, channel in [(True, "blue", 2), (False, "lime", 1)]:
            version = self.client.get("/toc").json["revision"]
            images = self.replace([color], inplace)
            self.assertEqual(self.path.stat().st_size, size)
            self.assertEqual(self.client.get("/original/1").data, images[0])
            self.assertEqual(self.client.get("/reader/0", headers={"X-Comic-Entry": "0.png"}).data, images[0])
            self.assertGreater(self.color(512)[channel], 240)
            self.assertNotEqual(version, self.client.get("/toc").json["revision"])
            self.assertEqual(self.client.get("/toc?page=1&v=" + version).status_code, 404)
            self.assertGreater(self.color(160)[channel], 240)
            self.assertEqual(self.generate(), (0, 1, 0))

    def test_shorter_archive_isolates_only_surplus_pages_after_success(self):
        self.replace(["red", "blue", "yellow"])
        self.assertEqual(self.generate(), (3, 0, 0))
        extra = self.folder / "p000002.avif"
        extra.write_bytes(b"legacy")
        unrelated = self.folder / "notes.txt"
        unrelated.write_bytes(b"keep")
        self.replace(["lime"])
        self.assertEqual(self.client.get("/count").json["count"], 1)
        self.assertEqual(self.client.get("/thumb/2").status_code, 404)
        self.assertEqual(self.generate(), (1, 0, 0))
        self.assertEqual(self.generate(), (0, 1, 0))
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertFalse(extra.exists())
        saved = self.root / "cache" / "recovered-legacy" / "17"
        self.assertEqual(len(list(saved.rglob("*.jpg"))), 2)
        self.assertEqual(next(saved.rglob(extra.name)).read_bytes(), b"legacy")
        self.replace(["red", "blue"])
        self.assertEqual(self.client.get("/count").json["count"], 2)
        self.assertEqual(self.generate(), (2, 0, 0))

    def test_failed_conversion_keeps_old_files_but_cannot_serve_them(self):
        self.replace(["red", "blue"])
        self.assertEqual(self.generate(), (2, 0, 0))
        self.replace(["yellow"])
        with patch.object(self.task, "_write_thumbnail", return_value=False):
            self.assertEqual(self.generate(), (0, 0, 1))
        self.assertEqual(len(list(self.folder.glob("*.jpg"))), 2)
        self.assertEqual(self.client.get("/thumb/2").status_code, 404)

    def test_corrupt_archive_and_cancelled_job_do_not_trim(self):
        self.replace(["red", "blue"])
        self.assertEqual(self.generate(), (2, 0, 0))
        self.path.write_bytes(b"truncated archive")
        with self.assertRaises(BadZipFile):
            self.generate()
        self.replace(["lime"])
        self.task.stat = thumbnail.STAT_CANCELLED
        self.assertEqual(self.generate(), (0, 0, 0))
        self.assertEqual(len(list(self.folder.glob("*.jpg"))), 2)
        self.assertFalse((self.root / "cache" / "recovered-legacy").exists())

    def test_replacement_during_count_write_keeps_previous_file(self):
        self.replace(["red"])
        self.assertEqual(self.generate(), (1, 0, 0))
        self.replace(["blue", "blue"])
        revision = thumbs.source_revision(self.path)
        self.replace(["yellow", "yellow"])
        with self.assertRaises(OSError):
            thumbs.write_cached_page_count(self.task.cache, 17, 2, self.path, revision)
        self.assertEqual((self.folder / "_page_count.txt").read_bytes(), b"1")


class AvifArchiveReplacementTest(_ArchiveFixture):
    @skipUnless(shutil.which("magick"), "Optional AVIF encoder")
    def test_real_avif_reorder_refreshes_worker_gallery_and_reader(self):
        images = []
        for color in ("red", "blue"):
            encoded = subprocess.run([shutil.which("magick"), "-size", "240x360", "xc:" + color, "avif:-"],
                                     capture_output=True, timeout=20)
            if encoded.returncode:
                self.skipTest("ImageMagick lacks AVIF support")
            images.append(encoded.stdout)
        for pages, channel in [(images, 0), (images[::-1], 2)]:
            with ZipFile(self.path, "w") as z:
                for i, data in enumerate(pages):
                    z.writestr("{}.avif".format(i), data)
            os.utime(self.path, (1000, 1000))
            self.assertEqual(self.generate(), (2, 0, 0))
            self.assertEqual(self.generate(), (0, 2, 0))
            self.assertGreater(self.color(160)[channel], 230)
            self.assertGreater(self.color(512)[channel], 230)
            version = self.client.get("/toc").json["revision"]
            with self.client.get("/toc?page=1&v=" + version) as toc:
                self.assertEqual(toc.mimetype, "image/webp")
                with Image.open(BytesIO(toc.data)) as img:
                    self.assertGreater(img.getpixel((0, 0))[channel], 230)
            self.assertEqual(self.client.get("/original/1").data, pages[0])
            self.assertEqual(self.client.get("/reader/0", headers={"X-Comic-Entry": "0.avif"}).data, pages[0])
