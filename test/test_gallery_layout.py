"""Immutable thumbnail orientations are generated off the gallery request path."""
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

import cps
from cps import content_thumbs, fs, jinjia

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, 'gd_path', mapping.name, create=True):
    from cps import cache_maintenance
    from cps.tasks import orphan_review, thumbnail


class GalleryLayoutTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.path = root / 'sample.cbz'
        self.book = SimpleNamespace(id=17, path='', data=[SimpleNamespace(format='CBZ', name='sample')])
        config = SimpleNamespace(config_calibre_dir=str(root))
        for obj, attr, value in [(fs.FileSystem, '_cache_dir', str(root / 'cache')),
                                 (thumbnail, 'config', config), (jinjia, 'config', config)]:
            override = patch.object(obj, attr, value)
            override.start()
            self.addCleanup(override.stop)
        self.task = thumbnail.TaskGenerateContentThumbnails()
        self.folder = Path(content_thumbs.content_book_dir(self.task.cache, self.book.id))
        self.layout = self.folder / content_thumbs.PAGE_LAYOUT_FILE
        self.pages = []
        with ZipFile(self.path, 'w') as archive:
            for number, size in enumerate([(30, 60), (80, 40), (90, 60)], 1):
                data = BytesIO()
                Image.new('RGB', size).save(data, 'JPEG')
                self.pages.append(data.getvalue())
                archive.writestr(str(number) + '.jpg', self.pages[-1])

    def test_legacy_cache_backfill_without_regeneration_and_constant_request_io(self):
        for number, data in enumerate(self.pages, 1):
            (self.folder / ('p%06d_w160.jpg' % number)).write_bytes(data)
        self.assertEqual(jinjia.gallery_page_layout(self.book), '')
        with patch.object(self.task, '_write_thumbnail', side_effect=AssertionError):
            self.assertEqual(self.task.create_book_content_thumbnails(self.book), (0, 3, 0))
        self.assertEqual(jinjia.gallery_page_layout(self.book), '011')
        self.assertIn(self.layout.name, cache_maintenance._entries(self.folder)[0])
        self.assertIn(self.layout.name, orphan_review._fingerprint(self.folder))
        with patch.object(Image, 'open') as opened, patch.object(content_thumbs, 'publish_thumbnail') as publish:
            self.assertEqual(self.task.create_book_content_thumbnails(self.book), (0, 3, 0))
            with patch('builtins.open', wraps=open) as files:
                self.assertEqual(jinjia.gallery_page_layout(self.book), '011')
                self.assertEqual(files.call_count, 1)
            opened.assert_not_called()
            publish.assert_not_called()

    def test_revision_order_and_corrupt_or_unavailable_hints(self):
        self.assertEqual(self.task.create_book_content_thumbnails(self.book), (3, 0, 0))
        self.assertEqual(jinjia.gallery_page_layout(self.book), '011')
        with patch.object(content_thumbs, 'PAGE_ORDER_VERSION', 'different'):
            self.assertEqual(jinjia.gallery_page_layout(self.book), '')
        self.layout.write_bytes(self.layout.read_bytes() + b'X')
        self.assertEqual(jinjia.gallery_page_layout(self.book), '')
        with patch.object(Image, 'open', side_effect=OSError):
            self.assertEqual(self.task.create_book_content_thumbnails(self.book), (0, 3, 0))
        self.assertEqual(self.task.create_book_content_thumbnails(self.book), (0, 3, 0))
        self.assertEqual(jinjia.gallery_page_layout(self.book), '011')
        replacement = self.path.with_suffix('.incoming')
        replacement.write_bytes(self.path.read_bytes())
        replacement.replace(self.path)
        self.assertEqual(jinjia.gallery_page_layout(self.book), '')
        # A byte-identical copy needs a new layout header but no new thumbnails.
        self.assertEqual(self.task.create_book_content_thumbnails(self.book), (0, 3, 0))
        self.assertEqual(jinjia.gallery_page_layout(self.book), '011')
        with ZipFile(replacement, 'w') as archive:
            for number, page in enumerate(reversed(self.pages), 1):
                archive.writestr(str(number) + '.jpg', page)
        replacement.replace(self.path)
        self.assertEqual(jinjia.gallery_page_layout(self.book), '')
        self.assertEqual(self.task.create_book_content_thumbnails(self.book), (3, 0, 0))
        self.assertEqual(jinjia.gallery_page_layout(self.book), '110')
