"""Cover changes and book metadata edits have independent lifetimes."""
from datetime import datetime, timedelta
from io import BytesIO
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from PIL import Image

if __package__:
    from . import test_thumbnail_generation_maintenance as fixture
else:
    import test_thumbnail_generation_maintenance as fixture
from cps import cache_maintenance, jinjia


class _CoverFixture(TestCase):
    def setUp(self):
        setup = fixture.ThumbnailGenerationTest()
        self.addCleanup(setup.doCleanups)
        setup.setUp()
        self.setup = setup
        self.config = fixture.helper.config
        self.source = setup.cover
        self.book = setup.book
        self.replace('red')
        self.assertEqual(setup.covers()[1:], (3, 0, 0))
        override = patch.object(jinjia, 'config', self.config)
        override.start()
        self.addCleanup(override.stop)
        self.app = Flask(__name__)

    def replace(self, color, size=(600, 850)):
        data = BytesIO()
        Image.new('RGB', size, color).save(data, 'JPEG')
        # Equalize length and restore the old mtime, as in a file sync.
        self.source.write_bytes(data.getvalue().ljust(20000, b'\x00'))
        os.utime(self.source, (1600000000, 1600000000))

    def request(self, resolution, query='', headers=None):
        with self.app.test_request_context('/cover/9' + query, headers=headers):
            response = fixture.helper.get_book_cover_internal(self.book, True, resolution)
            try:
                response.direct_passthrough = False
                data = response.get_data()
                if response.status_code == 200:
                    with Image.open(BytesIO(data)) as image:
                        color = image.getpixel((0, 0))
                        self.assertGreater(color[2], color[0])
                return response.status_code, response.headers, data
            finally:
                response.close()


class WandCoverReplacementTest(_CoverFixture):
    def test_wand_only_worker_keeps_valid_jpegs_and_repairs_corruption(self):
        if not hasattr(fixture.thumbnail, 'Image'):
            self.skipTest('Wand not available')
        with patch.object(fixture.thumbnail, 'use_PIL', False), patch.object(fixture.thumbnail, 'use_IM', True):
            self.book.last_modified = datetime.utcnow()
            self.assertEqual(self.setup.covers()[1:], (0, 3, 0))
            row = self.setup.session.query(fixture.ub.Thumbnail).filter_by(resolution=1).one()
            self.setup.cache_path(row).write_bytes(b'invalid')
            self.assertEqual(self.setup.covers()[1:], (1, 2, 0))
            self.assertEqual(self.setup.covers()[1:], (0, 3, 0))


class CoverReplacementTest(_CoverFixture):
    def test_same_length_and_time_refreshes_all_sizes_once(self):
        before = self.source.stat()
        self.replace('blue')
        after = self.source.stat()
        self.assertEqual((before.st_mtime_ns, before.st_size), (after.st_mtime_ns, after.st_size))
        self.assertEqual(self.setup.covers()[1:], (3, 0, 0))
        self.assertEqual(self.setup.covers()[1:], (0, 3, 0))
        for size in (1, 2, 3):
            self.assertEqual(self.request(size)[0], 200)

    def test_batch_metadata_edits_keep_all_local_sizes_and_http_validators(self):
        self.replace('blue')
        self.assertEqual(self.setup.covers()[1:], (3, 0, 0))
        version = jinjia.book_last_modified(self.book)
        url = '?c=' + version
        etag = self.request(1, url)[1]['ETag']
        before = self.setup.session.query(fixture.ub.Thumbnail.generated_at).order_by(fixture.ub.Thumbnail.id).all()
        with patch.object(fixture.thumbnail, '_encode_cover', wraps=fixture.thumbnail._encode_cover) as encode:
            for field in ('languages', 'series', 'tags', 'authors', 'title'):
                setattr(self.book, field, 'edited')
                self.book.last_modified = datetime.utcnow()
                self.assertEqual(jinjia.book_last_modified(self.book), version)
                self.assertEqual(self.request(1, url, {'If-None-Match': etag})[0], 304)
                self.assertEqual(self.setup.covers()[1:], (0, 3, 0))
            encode.assert_not_called()
        self.assertEqual(before, self.setup.session.query(fixture.ub.Thumbnail.generated_at)
                         .order_by(fixture.ub.Thumbnail.id).all())

    def test_mixed_batch_updates_only_the_replaced_cover(self):
        books = [self.book]
        for bid in (10, 11):
            folder = self.setup.root / str(bid)
            folder.mkdir()
            (folder / 'cover.jpg').write_bytes(self.source.read_bytes())
            books.append(SimpleNamespace(id=bid, path=folder.name, last_modified=self.book.last_modified))
        with patch.object(fixture.thumbnail.TaskGenerateCoverThumbnails, 'get_books_with_covers', return_value=books):
            task = fixture.thumbnail.TaskGenerateCoverThumbnails()
            task.run(None)
            self.assertEqual((task.generated, task.skipped, task.failed), (6, 3, 0))
            for book in books:
                book.last_modified = datetime.utcnow()
            self.replace('blue')
            with patch.object(fixture.thumbnail, '_encode_cover', wraps=fixture.thumbnail._encode_cover) as encode:
                task = fixture.thumbnail.TaskGenerateCoverThumbnails()
                task.run(None)
                self.assertEqual((task.generated, task.skipped, task.failed), (3, 6, 0))
                self.assertEqual([call.args[0].id for call in encode.call_args_list], [9, 9, 9])
        for resolution in (1, 2, 3):
            self.assertEqual(self.request(resolution)[0], 200)

    def test_metadata_edit_followed_by_atomic_replacement_refreshes_http_and_worker(self):
        with self.app.test_request_context('/cover/9'):
            old = fixture.helper.get_book_cover_internal(self.book, True, 1)
            etag = old.headers['ETag']
            old.close()
        self.book.last_modified = datetime.utcnow()
        self.assertEqual(self.setup.covers()[1:], (0, 3, 0))
        previous = self.source
        self.source = self.setup.root / 'incoming.jpg'
        self.replace('blue')
        self.source.replace(previous)
        self.source = previous
        status, headers, _ = self.request(1, headers={'If-None-Match': etag})
        self.assertEqual(status, 200)
        self.assertNotEqual(etag, headers['ETag'])
        self.assertEqual(self.setup.covers()[1:], (2, 1, 0))
        self.assertEqual(self.setup.covers()[1:], (0, 3, 0))

    def test_drive_still_uses_metadata_timestamp(self):
        row = self.setup.session.query(fixture.ub.Thumbnail).filter_by(resolution=1).one()
        cache = fixture.fs.FileSystem()
        with patch.object(self.config, 'config_use_google_drive', True):
            self.assertTrue(fixture.thumbnail.cover_is_current(cache, self.book, row))
            self.book.last_modified = row.generated_at + timedelta(seconds=1)
            self.assertFalse(fixture.thumbnail.cover_is_current(cache, self.book, row))

    def test_http_refreshes_without_waiting_for_next_job(self):
        version = jinjia.book_last_modified(self.book)
        self.replace('blue')
        current = jinjia.book_last_modified(self.book)
        self.assertNotEqual(version, current)
        status, headers, _ = self.request(1, '?c=' + current)
        self.assertEqual(status, 200)
        self.assertIn('immutable', headers['Cache-Control'])
        self.assertEqual(self.request(1, '?c=' + current, {'If-None-Match': headers['ETag']})[0], 304)
        self.assertNotIn('immutable', self.request(1, '?c=' + version)[1]['Cache-Control'])
        self.assertEqual(self.setup.covers()[1:], (2, 1, 0))

    def test_small_replacement_uses_original_and_new_validator(self):
        with self.app.test_request_context('/cover/9'):
            old = fixture.helper.get_book_cover_internal(self.book, True, 0)
            etag = old.headers['ETag']
            old.close()
        self.replace('blue', (120, 150))
        self.assertEqual(self.setup.covers()[1:], (0, 3, 0))
        for size in (0, 1, 2, 3):
            status, headers, data = self.request(size, headers={'If-None-Match': etag})
            self.assertEqual(status, 200)
            self.assertNotIn('immutable', headers['Cache-Control'])
            self.assertEqual(data, self.source.read_bytes())
        self.replace('blue')
        self.assertEqual(self.setup.covers()[1:], (3, 0, 0))

    def test_cover_replaced_after_conversion_is_not_published(self):
        row = self.setup.session.query(fixture.ub.Thumbnail).filter_by(resolution=1).one()
        path = self.setup.cache_path(row)
        original = path.read_bytes()
        self.replace('yellow')

        def changing_source(*args, **kwargs):
            self.replace('blue')
            return fixture.content_thumbs.publish_thumbnail(*args, **kwargs)

        with patch.object(fixture.thumbnail, 'publish_thumbnail', side_effect=changing_source):
            self.assertIsNone(fixture.helper.create_missing_book_cover_thumbnail(self.book, 1))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.request(1)[0], 200)

    def missing_counter(self):
        connection = self.setup.session.connection().connection
        connection.execute("ATTACH DATABASE ':memory:' AS catalog")
        connection.execute('CREATE TABLE catalog.books(id, path, has_cover)')
        connection.execute("INSERT INTO catalog.books VALUES(9, '', 1)")
        connection.execute('CREATE TABLE catalog.data(book, name, format)')
        self.setup.session.commit()

        def missing():
            db = self.setup.session.connection().connection
            return cache_maintenance._coverage(db, fixture.fs.FileSystem(), self.setup.root)['missing_covers']

        return missing

    def test_scan_excludes_stale_covers(self):
        missing = self.missing_counter()
        self.assertEqual(missing(), 0)
        self.replace('blue')
        self.assertEqual(missing(), 3)
        self.setup.covers()
        self.assertEqual(missing(), 0)

    def test_missing_generation_time_and_truncated_jpeg_are_not_counted(self):
        missing = self.missing_counter()
        small, medium, large = self.setup.session.query(fixture.ub.Thumbnail).order_by(
            fixture.ub.Thumbnail.resolution).all()
        small.generated_at = None
        medium.expiration = datetime.utcnow() + timedelta(days=1)
        self.setup.session.commit()
        path = self.setup.cache_path(large)
        path.write_bytes(path.read_bytes()[:-100])
        self.assertEqual(missing(), 2)
        self.assertEqual(self.setup.covers()[1:], (2, 1, 0))
        self.assertEqual(missing(), 0)

    def test_expired_missing_and_corrupt_files_are_repaired_only_once(self):
        self.replace('blue')
        self.assertEqual(self.setup.covers()[1:], (3, 0, 0))
        missing = self.missing_counter()
        self.assertEqual(missing(), 0)
        small, medium, large = self.setup.session.query(fixture.ub.Thumbnail).order_by(
            fixture.ub.Thumbnail.resolution).all()
        path = self.setup.cache_path(small)
        stamp = path.stat()
        path.write_bytes(b'\xff\xd8' + bytes(stamp.st_size - 4) + b'\xff\xd9')
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.setup.cache_path(medium).rename(self.setup.root / 'missing.jpg')
        large.expiration = datetime.utcnow() - timedelta(seconds=1)
        self.setup.session.commit()
        self.assertEqual(missing(), 3)
        self.assertEqual(self.request(1)[0], 200)
        self.assertEqual(missing(), 2)
        self.assertEqual(self.setup.covers()[1:], (2, 1, 0))
        self.assertEqual(missing(), 0)
        self.assertEqual(self.setup.covers()[1:], (0, 3, 0))
