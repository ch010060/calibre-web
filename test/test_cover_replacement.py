"""External cover changes leave the book ID and metadata timestamp untouched."""
from io import BytesIO
import os
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from PIL import Image

if __package__:
    from . import test_thumbnail_generation_maintenance as fixture
else:
    import test_thumbnail_generation_maintenance as fixture
from cps import cache_maintenance, jinjia


class CoverReplacementTest(TestCase):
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

    def test_same_length_and_time_refreshes_all_sizes_once(self):
        before = self.source.stat()
        self.replace('blue')
        after = self.source.stat()
        self.assertEqual((before.st_mtime_ns, before.st_size), (after.st_mtime_ns, after.st_size))
        self.assertEqual(self.setup.covers()[1:], (3, 0, 0))
        self.assertEqual(self.setup.covers()[1:], (0, 3, 0))
        for size in (1, 2, 3):
            self.assertEqual(self.request(size)[0], 200)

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

    def test_scan_excludes_stale_covers(self):
        connection = self.setup.session.connection().connection
        connection.execute("ATTACH DATABASE ':memory:' AS catalog")
        connection.execute('CREATE TABLE catalog.books(id, path, has_cover)')
        connection.execute("INSERT INTO catalog.books VALUES(9, '', 1)")
        connection.execute('CREATE TABLE catalog.data(book, name, format)')
        self.setup.session.commit()

        def missing():
            db = self.setup.session.connection().connection
            return cache_maintenance._coverage(db, fixture.fs.FileSystem(), self.setup.root)['missing_covers']

        self.assertEqual(missing(), 0)
        self.replace('blue')
        self.assertEqual(missing(), 3)
        self.setup.covers()
        self.assertEqual(missing(), 0)
