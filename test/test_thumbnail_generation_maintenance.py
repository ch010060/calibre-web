"""Cover and page refresh regressions with temporary files and in-memory SQL."""
import os
import shutil
import subprocess
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import scoped_session, sessionmaker

import cps
from cps import constants, content_thumbs, fs, ub
from cps.services.worker import STAT_FAIL, STAT_FINISH_SUCCESS

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, 'gd_path', mapping.name, create=True):
    from cps import helper, web
    from cps.tasks import thumbnail


class ThumbnailGenerationTest(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.book = SimpleNamespace(id=9, has_cover=True, path='', last_modified=datetime(2020, 1, 1),
                                    data=[SimpleNamespace(format='CBZ', name='sample')])
        self.cover = self.root / 'cover.jpg'
        self.archive = self.root / 'sample.cbz'
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        ub.Thumbnail.__table__.create(engine)
        self.session = scoped_session(sessionmaker(bind=engine))
        self.addCleanup(self.session.remove)
        config = SimpleNamespace(config_calibre_dir=root.name, config_use_google_drive=False,
                                 schedule_generate_book_covers=True, config_content_thumbs_enabled=True)
        for obj, name, value in (
            (fs.FileSystem, '_cache_dir', root.name),
            (thumbnail, 'config', config),
            (helper, 'config', config),
            (thumbnail, 'use_IM', False),
            (ub, 'session', self.session),
            (ub, 'get_new_session_instance', lambda: self.session)
        ):
            change = patch.object(obj, name, value, create=True)
            change.start()
            self.addCleanup(change.stop)

    def covers(self):
        task = thumbnail.TaskGenerateCoverThumbnails()
        with patch.object(task, 'get_books_with_covers', return_value=[self.book]):
            task.run(None)
        return task.stat, task.generated, task.skipped, task.failed

    def cache_path(self, row):
        return Path(fs.FileSystem().get_cache_file_path(row.filename, constants.CACHE_TYPE_THUMBNAILS))

    def test_worker_and_http_share_cover_policy_and_no_op_refresh(self):
        Image.new('RGB', (300, 500), 'red').save(self.cover)
        generated = helper.create_missing_book_cover_thumbnail(self.book, 1)
        with Image.open(self.cache_path(generated)) as image:
            self.assertEqual(image.size, (135, 225))
        self.assertEqual(self.covers(), (STAT_FINISH_SUCCESS, 1, 2, 0))
        self.assertEqual(self.covers(), (STAT_FINISH_SUCCESS, 0, 3, 0))
        self.assertIsNone(helper.create_missing_book_cover_thumbnail(self.book, 3))
        self.assertEqual(self.session.query(ub.Thumbnail).count(), 2)
        medium = self.session.query(ub.Thumbnail).filter_by(resolution=2).one()
        self.cache_path(medium).write_bytes(b'')
        self.assertEqual(self.covers(), (STAT_FINISH_SUCCESS, 1, 2, 0))

    def test_unavailable_encoder_and_broken_source_are_reported(self):
        with patch.object(thumbnail, 'use_PIL', False):
            self.assertEqual(self.covers()[0], STAT_FAIL)
        self.cover.write_bytes(b'')
        self.assertEqual(self.covers(), (STAT_FAIL, 0, 0, 3))
        self.assertEqual(self.session.query(ub.Thumbnail).count(), 0)

    def test_failed_publish_preserves_old_cover_and_does_not_register_missing_files(self):
        Image.new('RGB', (600, 850), 'red').save(self.cover)
        row = helper.create_missing_book_cover_thumbnail(self.book, 1)
        target = self.cache_path(row)
        os.utime(target, (1, 1))
        before = (row.generated_at, target.read_bytes())
        with patch.object(thumbnail, 'publish_thumbnail', side_effect=OSError):
            self.assertEqual(self.covers(), (STAT_FAIL, 0, 0, 3))
        row = self.session.query(ub.Thumbnail).one()
        self.assertEqual(before, (row.generated_at, target.read_bytes()))
        self.assertEqual(self.covers(), (STAT_FINISH_SUCCESS, 3, 0, 0))

    def test_failed_insert_commit_does_not_leave_an_unregistered_file(self):
        Image.new('RGB', (600, 850), 'blue').save(self.cover)
        with patch.object(self.session, 'commit', side_effect=RuntimeError):
            self.assertEqual(self.covers(), (STAT_FAIL, 0, 0, 3))
        self.assertEqual(self.session.query(ub.Thumbnail).count(), 0)
        self.assertEqual(list(self.root.rglob('*.jpg')), [self.cover])

    def test_book_clear_cannot_remove_series_with_same_id(self):
        Image.new('RGB', (600, 850), 'blue').save(self.cover)
        self.assertEqual(self.covers(), (STAT_FINISH_SUCCESS, 3, 0, 0))
        row = ub.Thumbnail(entity_id=self.book.id, type=constants.THUMBNAIL_TYPE_SERIES)
        self.session.add(row)
        self.session.commit()
        path = self.cache_path(row)
        path.write_bytes(b'series')
        thumbnail.TaskClearCoverThumbnailCache(self.book.id).run(None)
        self.assertEqual(self.session.query(ub.Thumbnail).one().type, constants.THUMBNAIL_TYPE_SERIES)
        self.assertEqual(path.read_bytes(), b'series')

    def test_stale_modern_and_legacy_pages_are_not_reused(self):
        buf = BytesIO()
        Image.new('RGB', (200, 300), 'blue').save(buf, format='JPEG')
        with ZipFile(self.archive, 'w') as archive:
            archive.writestr('one.jpg', buf.getvalue())
        task = thumbnail.TaskGenerateContentThumbnails()
        key = content_thumbs.content_thumb_key(9, 1, 160, 'jpg')
        directory = Path(content_thumbs.content_book_dir(task.cache, 9))
        for name in (key, 'p000001_w160.jpg', 'p000001.jpg'):
            entry = directory / name
            entry.write_bytes(b'stale')
            os.utime(entry, (1, 1))
        self.assertIsNone(web._send_cached_content_thumbnail_if_available(task.cache, 9, 1, 160, self.archive))
        data, mime = web._render_content_thumbnail(task.cache, 9, 1, 160, self.archive, None,
                                                   'jpg', lambda index: buf.getvalue())
        self.assertEqual(mime, 'image/jpeg')
        self.assertEqual(Image.open(BytesIO(data)).size, (160, 240))
        os.utime(directory / key, (1, 1))
        self.assertEqual(task.create_book_content_thumbnails(self.book), (1, 0, 0))
        self.assertEqual(task.create_book_content_thumbnails(self.book), (0, 1, 0))

    def test_failed_page_never_reports_success(self):
        task = thumbnail.TaskGenerateContentThumbnails()
        with patch.object(task, 'get_books_with_comic_archives', return_value=[self.book]), \
                patch.object(task, 'create_book_content_thumbnails', return_value=(2, 1, 1)):
            task.run(None)
        self.assertEqual(task.stat, STAT_FAIL)
        self.assertEqual((task.generated, task.skipped, task.failed), (2, 1, 1))

    @skipUnless(shutil.which('magick'), 'ImageMagick is optional')
    def test_real_avif_page_creates_reusable_webp(self):
        result = subprocess.run([shutil.which('magick'), '-size', '320x480', 'xc:navy', 'avif:-'],
                                capture_output=True, timeout=20)
        if result.returncode:
            self.skipTest('AVIF encoding is unavailable')
        with ZipFile(self.archive, 'w') as archive:
            archive.writestr('one.avif', result.stdout)
        task = thumbnail.TaskGenerateContentThumbnails()
        self.assertEqual(task.create_book_content_thumbnails(self.book), (1, 0, 0))
        key = content_thumbs.content_thumb_key(9, 1, 160, 'avif')
        with Image.open(content_thumbs.content_cache_file_path(task.cache, 9, key)) as image:
            image.load()
            self.assertEqual((image.format, image.size), ('WEBP', (160, 240)))
        self.assertEqual(task.create_book_content_thumbnails(self.book), (0, 1, 0))

    def test_archive_replaced_during_conversion_never_publishes_old_data(self):
        with ZipFile(self.archive, 'w') as archive:
            archive.writestr('one.avif', b'old')

        def replace(*args, **kwargs):
            with ZipFile(self.root / 'new.cbz', 'w') as new:
                new.writestr('one.avif', b'new')
            (self.root / 'new.cbz').replace(self.archive)
            return b'old result'

        task = thumbnail.TaskGenerateContentThumbnails()
        with patch.object(thumbnail, 'magick_thumbnail', side_effect=replace):
            self.assertEqual(task.create_book_content_thumbnails(self.book), (0, 0, 1))
        key = content_thumbs.content_thumb_key(9, 1, 160, 'avif')
        self.assertFalse(Path(content_thumbs.content_cache_file_path(task.cache, 9, key)).exists())
