"""Cover changes and book metadata edits have independent lifetimes."""
from datetime import datetime, timedelta
from io import BytesIO
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from PIL import Image, ImageOps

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
    def _cover_workers(self):
        import gevent
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from cps import cover_jobs

        engine = create_engine('sqlite:///' + str(self.setup.root / 'covers.db'))
        fixture.ub.Thumbnail.__table__.create(engine)
        self.addCleanup(engine.dispose)
        session = Session(bind=engine)
        self.addCleanup(session.close)
        for change in (patch.object(fixture.ub, 'session', session),
                       patch.object(cover_jobs, 'config', self.config)):
            change.start()
            self.addCleanup(change.stop)
        self.replace('blue')
        return gevent, cover_jobs

    def test_gevent_misses_share_one_worker_and_reject_excess_without_an_original(self):
        from threading import Event, get_ident
        gevent, jobs = self._cover_workers()
        encode = fixture.thumbnail._encode_cover
        threads = []
        release = Event()

        def hold(*args):
            threads.append(get_ident())
            release.wait(5)
            return encode(*args)

        with patch.object(fixture.thumbnail, '_encode_cover', hold), patch.object(jobs, '_MAX_JOBS', 1):
            first = gevent.spawn(self.request, 1)
            second = gevent.spawn(self.request, 1)
            try:
                with gevent.Timeout(3):
                    while not threads:
                        gevent.sleep(.001)
                queued = gevent.spawn(self.request, 2)
                gevent.sleep(0)
                self.assertFalse(queued.ready())
                self.assertEqual(len(jobs._state.covers.jobs), 1)
                with patch.object(jobs, '_MAX_REQUESTS', 3):
                    status, headers, body = gevent.spawn(self.request, 1).get(timeout=2)
                self.assertEqual((status, body, headers['Retry-After']), (503, b'', '1'))
                self.assertIn('no-store', headers['Cache-Control'])
                self.assertNotIn('ETag', headers)
            finally:
                release.set()
            responses = [task.get(timeout=3) for task in (first, second)]
            self.assertEqual([r[0] for r in responses], [200, 200])
            self.assertEqual(responses[0][2], responses[1][2])
            self.assertEqual(queued.get(timeout=3)[0], 200)
            self.assertEqual(gevent.spawn(self.request, 1).get(timeout=3)[2], responses[0][2])
        self.assertEqual(len(threads), 2)
        self.assertNotIn(get_ident(), threads)

    def test_gevent_retries_replaced_source_once_without_caching_the_old_url(self):
        gevent, _ = self._cover_workers()
        encode = fixture.thumbnail._encode_cover
        self.replace('red')
        version = jinjia.book_last_modified(self.book)

        def replace_once(*args):
            data = encode(*args)
            if worker.call_count == 1:
                self.replace('blue')
            return data

        with patch.object(fixture.thumbnail, '_encode_cover', side_effect=replace_once) as worker:
            status, headers, body = gevent.spawn(self.request, 1, '?c=' + version).get(timeout=3)
            self.assertEqual((worker.call_count, status), (2, 200))
            self.assertIn('no-store', headers['Cache-Control'])
            self.assertNotIn('ETag', headers)
            self.assertNotIn('Last-Modified', headers)
            self.assertNotEqual(body, self.source.read_bytes())

    def test_gevent_error_recovers_and_small_original_still_works(self):
        gevent, _ = self._cover_workers()
        with patch.object(fixture.thumbnail, '_encode_cover', side_effect=OSError()):
            status, headers, body = gevent.spawn(self.request, 1).get(timeout=3)
            self.assertEqual((status, body), (503, b''))
            self.assertIn('no-store', headers['Cache-Control'])
        self.assertEqual(gevent.spawn(self.request, 1).get(timeout=3)[0], 200)
        self.replace('blue', (80, 120))
        self.assertEqual(gevent.spawn(self.request, 2).get(timeout=3)[2], self.source.read_bytes())

    def test_missing_source_keeps_generic_cover_and_kobo_404(self):
        from werkzeug.exceptions import NotFound
        gevent, _ = self._cover_workers()
        self.book.path = 'missing'

        def missing():
            with self.app.test_request_context('/cover/9'):
                response = fixture.helper.get_book_cover_internal(self.book, True, 1)
                self.assertEqual(response.status_code, 200)
                response.close()
                with self.assertRaises(NotFound):
                    fixture.helper.get_book_cover_internal(self.book, False, 1)

        gevent.spawn(missing).get(timeout=3)

    def test_gevent_cover_read_is_pinned_to_the_library_even_during_a_temporary_switch(self):
        gevent, _ = self._cover_workers()
        alternate = self.setup.root / 'other'
        alternate.mkdir()
        Image.new('RGB', (600, 850), 'red').save(alternate / 'cover.jpg')
        encode = fixture.thumbnail._encode_cover

        def switch_for_open(*args):
            with patch.object(self.config, 'config_calibre_dir', str(alternate)):
                return encode(*args)

        with patch.object(fixture.thumbnail, '_encode_cover', switch_for_open):
            first = gevent.spawn(self.request, 1).get(timeout=3)
        self.assertEqual(first[0], 200)
        self.assertEqual(self.request(1)[2], first[2])

    def test_swap_after_freshness_check_never_gives_old_bytes_a_new_etag(self):
        version = jinjia.book_last_modified(self.book)
        send = fixture.helper._send_book_cover

        def swap(*args, **kwargs):
            self.replace('blue')
            return send(*args, **kwargs)

        with patch.object(fixture.helper, '_send_book_cover', swap):
            status, headers, data = self.request(3, '?c=' + version)
        self.assertEqual((status, data), (200, self.source.read_bytes()))
        self.assertIn('no-store', headers['Cache-Control'])
        self.assertNotIn('ETag', headers)
        current = jinjia.book_last_modified(self.book)
        self.assertNotEqual(version, current)
        self.assertEqual(self.request(3, '?c=' + current)[0], 200)

    def test_replaced_webp_decision_cannot_serve_the_jpeg_marker_or_a_304(self):
        art = Image.effect_mandelbrot((600, 850), (-3, -2, 2, 1), 32)
        ImageOps.colorize(art, 'blue', 'white').save(self.source)
        self.setup.covers()
        url = '?c=' + jinjia.book_last_modified(self.book)
        accept = {'Accept': 'image/webp,image/jpeg'}
        _, prior, _ = self.request(3, url, accept)
        self.assertEqual(prior['Content-Type'], 'image/webp')
        choice = fixture.helper.cover_webp_choice

        def change_decision(path):
            self.assertTrue(choice(path))
            with open(path + '.webp', 'wb') as marker:
                marker.write(b'JPEG')
            return True

        with patch.object(fixture.helper, 'cover_webp_choice', change_decision):
            status, headers, data = self.request(3, url, {**accept, 'If-None-Match': prior['ETag']})
        self.assertEqual((status, headers['Content-Type'], data), (200, 'image/jpeg', self.source.read_bytes()))
        self.assertIn('no-store', headers['Cache-Control'])
        self.assertNotIn('ETag', headers)

    def test_worker_negotiates_webp_only_for_current_medium_and_large_covers(self):
        art = Image.effect_mandelbrot((600, 850), (-3, -2, 2, 1), 32)
        ImageOps.colorize(art, 'blue', 'white').save(self.source)
        url = '?c=' + jinjia.book_last_modified(self.book)
        accept = {'Accept': 'image/webp,image/*,*/*;q=0.8'}
        with patch.object(fixture.thumbnail, 'ensure_cover_webp') as encode:
            self.assertEqual(self.request(3, url, accept)[1]['Content-Type'], 'image/jpeg')
            encode.assert_not_called()
        self.assertEqual(self.setup.covers()[1:], (2, 1, 0))
        for size in (2, 3):
            status, headers, data = self.request(size, url, accept)
            self.assertEqual((status, headers['Content-Type']), (200, 'image/webp'))
            self.assertIn('Accept', headers['Vary'])
            self.assertEqual(headers['Cache-Control'], 'private, max-age=31536000, immutable')
            jpeg = self.request(size, url, {'Accept': '*/*'})
            self.assertEqual(jpeg[1]['Content-Type'], 'image/jpeg')
            self.assertNotEqual(headers['ETag'], jpeg[1]['ETag'])
            self.assertLess(len(data), len(jpeg[2]))
            with Image.open(BytesIO(data)) as image, Image.open(BytesIO(jpeg[2])) as original:
                self.assertEqual(image.size, original.size)
            conditional = {**accept, 'If-None-Match': headers['ETag']}
            self.assertEqual(self.request(size, url, conditional)[0], 304)
            self.assertEqual(self.request(size, url, {'Accept': 'image/webp;q=0,*/*'})[1]['Content-Type'], 'image/jpeg')
        self.assertNotIn('Accept', self.request(1, url, accept)[1].get('Vary', ''))
        with patch.object(fixture.thumbnail, '_encode_cover_webp') as encode:
            self.assertEqual(self.setup.covers()[1:], (0, 3, 0))
            encode.assert_not_called()
        row = self.setup.session.query(fixture.ub.Thumbnail).filter_by(resolution=2).one()
        path = self.setup.cache_path(row).with_suffix('.jpg.webp')
        path.write_bytes(path.read_bytes()[:32])
        self.assertEqual(self.request(2, url, accept)[1]['Content-Type'], 'image/jpeg')
        self.setup.covers()
        self.assertEqual(self.request(2, url, accept)[1]['Content-Type'], 'image/webp')
        old = url
        self.replace('navy')
        url = '?c=' + jinjia.book_last_modified(self.book)
        self.assertNotEqual(old, url)
        self.assertNotIn('immutable', self.request(3, old, accept)[1]['Cache-Control'])
        self.assertEqual(self.request(3, url, accept)[1]['Content-Type'], 'image/jpeg')

    def test_worker_remembers_jpeg_choice_and_clears_it_with_the_thumbnail(self):
        self.replace('blue')
        with patch.object(fixture.thumbnail, '_encode_cover_webp', return_value=b'JPEG') as encode:
            self.setup.covers()
            self.setup.covers()
            self.assertEqual(encode.call_count, 2)
        row = self.setup.session.query(fixture.ub.Thumbnail).filter_by(resolution=3).one()
        path = self.setup.cache_path(row)
        self.assertIs(fixture.thumbnail.cover_webp_choice(str(path)), False)
        url = '?c=' + jinjia.book_last_modified(self.book)
        self.assertEqual(self.request(3, url, {'Accept': 'image/webp,image/*'})[1]['Content-Type'], 'image/jpeg')
        self.assertTrue(fixture.thumbnail.TaskClearCoverThumbnailCache(9).delete_thumbnail(row))
        self.assertFalse(path.exists())
        self.assertFalse(path.with_suffix('.jpg.webp').exists())

    def test_mid_encode_change_does_not_publish_a_stale_webp(self):
        row = self.setup.session.query(fixture.ub.Thumbnail).filter_by(resolution=2).one()
        path = self.setup.cache_path(row)
        alternate = path.with_suffix('.jpg.webp')
        previous = alternate.stat().st_mtime_ns
        self.replace('blue')
        self.request(2)

        def change_cover(source, jpeg):
            self.replace('navy')
            return b'JPEG'

        with patch.object(fixture.thumbnail, '_encode_cover_webp', side_effect=change_cover) as encode:
            fixture.thumbnail.ensure_cover_webp(str(self.source), str(path))
            encode.assert_called_once()
        self.assertEqual(previous, alternate.stat().st_mtime_ns)
        self.assertIsNone(fixture.thumbnail.cover_webp_choice(str(path)))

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
