# -*- coding: utf-8 -*-

#   This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
#     Copyright (C) 2020 monkey
#
#   This program is free software: you can redistribute it and/or modify
#   it under the terms of the GNU General Public License as published by
#   the Free Software Foundation, either version 3 of the License, or
#   (at your option) any later version.
#
#   This program is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#   GNU General Public License for more details.
#
#   You should have received a copy of the GNU General Public License
#   along with this program. If not, see <http://www.gnu.org/licenses/>.

import os
import stat
import tarfile
import zipfile
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from urllib.request import urlopen

from .. import constants
from ..cover_cache import current_cover_file
from cps import config, db, fs, gdriveutils, logger, ub
from cps.config_sql import resolve_unrar_binary
from cps.services.worker import CalibreTask, STAT_CANCELLED, STAT_ENDED
from cps.task_progress import partial, report, skipped as mark_skipped
from datetime import datetime
from functools import lru_cache
from sqlalchemy import func, text, or_
from flask_babel import lazy_gettext as N_

from ..content_thumbs import content_book_dir, content_cache_file_path, content_thumb_key, existing_content_cache, \
    migrated_content_key, legacy_content_thumb_key, parse_legacy_content_key, write_cached_page_count, comic_page_names
from ..content_thumbs import cache_file_is_current, magick_thumbnail, publish_thumbnail, read_cached_page_count, \
    cache_page_layout, isolate_surplus_pages, render_slots, source_revision, thumbnail_lock
from ..content_thumbs import ARCHIVE_PROOF, check_archive_move, record_archive_pages
from .archive_check import ArchiveCheck

try:
    from wand.exceptions import WandException
    from wand.image import Image
    use_IM = True
except (ImportError, RuntimeError) as e:
    use_IM = False

try:
    from PIL import Image as PILImage
    from PIL import ImageChops, ImageFilter, ImageStat, features
    use_PIL = True
except ImportError:
    use_PIL = False


CONTENT_THUMB_WIDTH = 160


def get_resize_height(resolution):
    return int(225 * resolution)


def get_resize_width(resolution, original_width, original_height):
    height = get_resize_height(resolution)
    percent = (height / float(original_height))
    width = int((float(original_width) * float(percent)))
    return width if width % 2 == 0 else width + 1


def get_best_fit(width, height, image_width, image_height):
    resize_width = int(width / 2.0)
    resize_height = int(height / 2.0)
    aspect_ratio = image_width / image_height

    # If this image's aspect ratio is different from the first image, then resize this image
    # to fill the width and height of the first image
    if aspect_ratio < width / height:
        resize_width = int(width / 2.0)
        resize_height = image_height * int(width / 2.0) / image_width

    elif aspect_ratio > width / height:
        resize_width = image_width * int(height / 2.0) / image_height
        resize_height = int(height / 2.0)

    return {'width': resize_width, 'height': resize_height}


@lru_cache(maxsize=16384)
def _readable_cover_jpeg(path, revision):
    """Decode once per file revision. Only the result, never pixels, is retained."""
    if use_PIL:
        with PILImage.open(path, formats=('JPEG',)) as image:
            image.draft('RGB', (1, 1))
            image.load()
            return True
    if use_IM:
        try:
            with open(path, 'rb') as stream, Image(file=stream, format='jpeg') as image:
                return image.format == 'JPEG'
        except WandException:
            return False
    # Existing thumbnails remain usable on hosts without an encoder.
    return True


def local_cover_is_current(source, path):
    """Use the actual local cover and derived JPEG, independent of catalog edits."""
    try:
        cached = os.stat(path)
        if not current_cover_file(source, cached):
            return False
        revision = (cached.st_dev, cached.st_ino, cached.st_size, cached.st_mtime_ns, cached.st_ctime_ns)
        return _readable_cover_jpeg(os.fspath(path), revision)
    except (OSError, ValueError, SyntaxError):
        return False


def cover_is_current(cache, book, thumbnail):
    if not thumbnail or not thumbnail.filename or not thumbnail.generated_at:
        return False
    try:
        path = cache.get_cache_file_path(thumbnail.filename, constants.CACHE_TYPE_THUMBNAILS)
        if config.config_use_google_drive:
            return (not book.last_modified or book.last_modified <= thumbnail.generated_at) and \
                os.stat(path).st_size > 0
        source = os.stat(os.path.join(config.config_calibre_dir, book.path, 'cover.jpg'))
        return local_cover_is_current(source, path)
    except OSError:
        return False


def _encode_cover(book, resolution, source_path):
    """Return JPEG bytes, or None when the original already fits."""
    height = get_resize_height(resolution)
    if source_path is None:
        if not gdriveutils.is_gdrive_ready():
            raise RuntimeError('Google Drive is not ready')
        link = gdriveutils.get_cover_via_gdrive(book.path)
        if not link:
            raise FileNotFoundError('Google Drive cover missing')
        with urlopen(link, timeout=30) as source:
            stream = BytesIO(source.read())
    else:
        stream = open(source_path, 'rb')
    with stream:
        if use_PIL:
            with PILImage.open(stream) as image:
                if image.height <= height:
                    return None
                width = max(1, round(image.width * height / image.height))
                resized = image.convert('RGB').resize((width, height), PILImage.LANCZOS)
                output = BytesIO()
                resized.save(output, format='JPEG', quality=85, optimize=True)
                return output.getvalue()
        if use_IM:
            with Image(file=stream) as image:
                if image.height <= height:
                    return None
                width = get_resize_width(resolution, image.width, image.height)
                image.resize(width=width, height=height, filter='lanczos')
                return image.make_blob(format='jpeg')
        raise RuntimeError('No cover encoder available')


def cover_webp_choice(jpeg):
    """True for a current WebP, False for a recorded JPEG win, None if undecided."""
    try:
        path = jpeg + '.webp'
        info = os.lstat(path)
        original = os.stat(jpeg)
        if not stat.S_ISREG(info.st_mode) or info.st_mtime_ns < max(original.st_mtime_ns, original.st_ctime_ns):
            return None
        with open(path, 'rb') as stream:
            header = stream.read(12)
        if header == b'JPEG':
            return False
        if (header[:4] == b'RIFF' and header[8:] == b'WEBP' and
                int.from_bytes(header[4:8], 'little') + 8 == info.st_size < original.st_size):
            return True
    except OSError:
        return None


def _encode_cover_webp(source, jpeg):
    """Compare with the actual JPEG at its exact dimensions, including older Wand output."""
    def error(image, reference):
        return sum(ImageStat.Stat(ImageChops.difference(image, reference)).sum2)

    def edges(image):
        return image.convert('L').filter(ImageFilter.FIND_EDGES)

    with PILImage.open(source) as image, PILImage.open(jpeg) as current:
        if image.getexif().get(274, 1) != 1:
            return b'JPEG'
        reference = image.convert('RGB').resize(current.size, PILImage.LANCZOS)
        stream = BytesIO()
        reference.save(stream, format='WEBP', quality=85, method=4)
        if stream.tell() >= os.stat(jpeg).st_size:
            return b'JPEG'
        prior = current.convert('RGB')
        with PILImage.open(stream) as decoded:
            candidate = decoded.convert('RGB')
        detail = edges(reference)
        if (error(candidate, reference) > error(prior, reference) or
                error(edges(candidate), detail) > error(edges(prior), detail)):
            return b'JPEG'
        return stream.getvalue()


def ensure_cover_webp(source, jpeg):
    """Offline only. Remember both outcomes so an unchanged book costs no re-encoding."""
    if not use_PIL or not features.check('webp') or cover_webp_choice(jpeg) is not None:
        return
    revision = source_revision(jpeg)
    before = source_revision(source)
    if not current_cover_file(os.stat(source), os.stat(jpeg)):
        return
    data = _encode_cover_webp(source, jpeg)
    if before == source_revision(source):
        publish_thumbnail(jpeg + '.webp', data, source=jpeg, revision=revision)


def ensure_cover_thumbnail(session, cache, book, resolution, library=None):
    """Serialize misses from HTTP and worker threads and publish only completed files."""
    if library is None and not config.config_use_google_drive:
        library = config.config_calibre_dir
    source = os.path.join(library, book.path, 'cover.jpg') if library is not None else None
    with thumbnail_lock(book.id, 0, resolution):
        if library is not None and (config.config_use_google_drive or library != config.config_calibre_dir):
            raise OSError('Library changed while waiting for cover')
        thumbnail = session.query(ub.Thumbnail).filter(
            ub.Thumbnail.type == constants.THUMBNAIL_TYPE_COVER,
            ub.Thumbnail.entity_id == book.id,
            ub.Thumbnail.resolution == resolution,
        ).populate_existing().first()
        now = datetime.utcnow()
        if thumbnail and (not thumbnail.expiration or thumbnail.expiration > now) and \
                cover_is_current(cache, book, thumbnail):
            return thumbnail, False

        revision = source_revision(source) if source else None
        data = _encode_cover(book, resolution, source)
        if source and (config.config_use_google_drive or library != config.config_calibre_dir
                       or source_revision(source) != revision):
            raise OSError('Cover changed during thumbnail generation')
        if data is None:
            return None, False
        if not data:
            raise ValueError('Cover encoder returned no data')
        is_new = thumbnail is None
        if is_new:
            thumbnail = ub.Thumbnail(entity_id=book.id, type=constants.THUMBNAIL_TYPE_COVER,
                                     format='jpeg', resolution=resolution)
            session.add(thumbnail)
        thumbnail.generated_at = now
        thumbnail.expiration = None
        session.flush()
        filename = thumbnail.filename
        path = cache.get_cache_file_path(filename, constants.CACHE_TYPE_THUMBNAILS)
        publish_thumbnail(path, data, source=source, revision=revision)
        try:
            session.commit()
        except Exception:
            # A fresh UUID has no committed row to find its file on the next scan.
            if is_new:
                cache.delete_cache_file(filename, constants.CACHE_TYPE_THUMBNAILS)
            raise
        return thumbnail, True


class TaskGenerateCoverThumbnails(CalibreTask):
    def __init__(self, book_id=-1, task_message=''):
        super(TaskGenerateCoverThumbnails, self).__init__(task_message)
        self.log = logger.create()
        self.book_id = book_id
        self.app_db_session = ub.get_new_session_instance()
        self.cache = fs.FileSystem()
        self.resolutions = [
            constants.COVER_THUMBNAIL_SMALL,
            constants.COVER_THUMBNAIL_MEDIUM,
            constants.COVER_THUMBNAIL_LARGE,
        ]
        self.generated = self.skipped = self.failed = 0

    def run(self, worker_thread, *, guard=None):
        try:
            if self.stat in (STAT_CANCELLED, STAT_ENDED):
                return
            if not (use_PIL or use_IM):
                self._handleError('Cover thumbnails require Pillow or Wand')
                return
            self.message = 'Scanning Books'
            report("covers")
            books = self.get_books_with_covers(self.book_id)
            report("covers", 0, len(books), "books")
            for index, book in enumerate(books):
                if guard:
                    guard()
                for resolution in self.resolutions:
                    if self.stat in (STAT_CANCELLED, STAT_ENDED):
                        return
                    try:
                        item, generated = ensure_cover_thumbnail(self.app_db_session, self.cache, book, resolution)
                        if generated:
                            self.generated += 1
                        else:
                            self.skipped += 1
                        if item and resolution >= constants.COVER_THUMBNAIL_MEDIUM and not config.config_use_google_drive:
                            try:
                                jpeg = self.cache.get_cache_file_path(item.filename, constants.CACHE_TYPE_THUMBNAILS)
                                source = os.path.join(config.config_calibre_dir, book.path, 'cover.jpg')
                                ensure_cover_webp(source, jpeg)
                            except Exception as ex:
                                # A codec failure must not turn a successfully published JPEG into a failed cover.
                                self.log.warning('WebP skipped for book %s: %s', book.id, type(ex).__name__)
                    except Exception as ex:
                        self.app_db_session.rollback()
                        self.failed += 1
                        self.log.debug('Cover thumbnail failed for book %s: %s', book.id, type(ex).__name__)
                self.progress = (index + 1) / len(books)
                report("covers", index + 1, len(books), "books",
                       generated=self.generated, skipped=self.skipped, failed=self.failed)
                self.message = N_(
                    u'Generated %(generated)s cover thumbnails, skipped %(skipped)s, failed %(failed)s',
                    generated=self.generated, skipped=self.skipped, failed=self.failed
                )
            if self.stat not in (STAT_CANCELLED, STAT_ENDED):
                if self.failed:
                    if self.generated or self.skipped:
                        partial()
                    self._handleError(self.message)
                else:
                    self._handleSuccess()
        finally:
            self.app_db_session.remove()

    def get_books_with_covers(self, book_id=-1):
        filter_exp = (db.Books.id == book_id) if book_id != -1 else True
        calibre_db = db.CalibreDB(expire_on_commit=False, init=True)
        try:
            return calibre_db.session.query(db.Books).filter(db.Books.has_cover == 1).filter(filter_exp).all()
        finally:
            calibre_db.session.close()

    @property
    def name(self):
        return N_('Cover Thumbnails')

    def __str__(self):
        if self.book_id > 0:
            return "Add Cover Thumbnails for Book {}".format(self.book_id)
        else:
            return "Generate Cover Thumbnails"

    @property
    def is_cancellable(self):
        return True


class TaskGenerateSeriesThumbnails(CalibreTask):
    def __init__(self, task_message=''):
        super(TaskGenerateSeriesThumbnails, self).__init__(task_message)
        self.log = logger.create()
        self.app_db_session = ub.get_new_session_instance()
        self.calibre_db = db.CalibreDB(expire_on_commit=False, init=True)
        self.cache = fs.FileSystem()
        self.resolutions = [
            constants.COVER_THUMBNAIL_SMALL,
            constants.COVER_THUMBNAIL_MEDIUM,
            constants.COVER_THUMBNAIL_LARGE,
        ]

    def run(self, worker_thread):
        try:
            if self.stat in (STAT_CANCELLED, STAT_ENDED):
                return
            if not self.calibre_db.session or not use_IM:
                self._handleError('Series thumbnails require a database and Wand')
                return
            self.message = 'Scanning Series'
            report("series")
            all_series = self.get_series_with_four_plus_books()
            count = len(all_series)
            report("series", 0, count, "series")
            self.generated = self.skipped = self.failed = 0
            for i, series in enumerate(all_series):
                if self.stat in (STAT_CANCELLED, STAT_ENDED):
                    return
                series_thumbnails = self.get_series_thumbnails(series.id)
                series_books = self.get_series_books(series.id)

                # Generate new thumbnails for missing covers
                resolutions = list(map(lambda t: t.resolution, series_thumbnails))
                missing_resolutions = list(set(self.resolutions).difference(resolutions))
                for resolution in missing_resolutions:
                    if self.stat in (STAT_CANCELLED, STAT_ENDED):
                        return
                    if self.create_series_thumbnail(series, series_books, resolution):
                        self.generated += 1
                    else:
                        self.failed += 1

                # Replace outdated or missing thumbnails
                for thumbnail in series_thumbnails:
                    if self.stat in (STAT_CANCELLED, STAT_ENDED):
                        return
                    if (any(book.last_modified > thumbnail.generated_at for book in series_books)
                            or not self.cache.get_cache_file_exists(thumbnail.filename, constants.CACHE_TYPE_THUMBNAILS)):
                        if self.update_series_thumbnail(series_books, thumbnail):
                            self.generated += 1
                        else:
                            self.failed += 1
                    else:
                        self.skipped += 1
                self.progress = (i + 1) / count
                report("series", i + 1, count, "series",
                       generated=self.generated, skipped=self.skipped, failed=self.failed)
                self.message = N_('Generated {0} series thumbnails').format(self.generated)

            if self.stat in (STAT_CANCELLED, STAT_ENDED):
                return
            if self.failed:
                if self.generated or self.skipped:
                    partial()
                self._handleError('Series thumbnails failed: {}'.format(self.failed))
                return
            if not self.generated:
                self.self_cleanup = True
            self._handleSuccess()
        finally:
            self.app_db_session.remove()
            if self.calibre_db.session is not None:
                self.calibre_db.session.close()

    def get_series_with_four_plus_books(self):
        return self.calibre_db.session \
            .query(db.Series) \
            .join(db.books_series_link) \
            .join(db.Books) \
            .filter(db.Books.has_cover == 1) \
            .group_by(text('books_series_link.series')) \
            .having(func.count('book_series_link') > 3) \
            .all()

    def get_series_books(self, series_id):
        return self.calibre_db.session \
            .query(db.Books) \
            .join(db.books_series_link) \
            .join(db.Series) \
            .filter(db.Books.has_cover == 1) \
            .filter(db.Series.id == series_id) \
            .all()

    def get_series_thumbnails(self, series_id):
        return self.app_db_session \
            .query(ub.Thumbnail) \
            .filter(ub.Thumbnail.type == constants.THUMBNAIL_TYPE_SERIES) \
            .filter(ub.Thumbnail.entity_id == series_id) \
            .filter(or_(ub.Thumbnail.expiration.is_(None), ub.Thumbnail.expiration > datetime.utcnow())) \
            .all()

    def create_series_thumbnail(self, series, series_books, resolution):
        thumbnail = ub.Thumbnail()
        thumbnail.type = constants.THUMBNAIL_TYPE_SERIES
        thumbnail.entity_id = series.id
        thumbnail.format = 'jpeg'
        thumbnail.resolution = resolution

        self.app_db_session.add(thumbnail)
        try:
            self.app_db_session.commit()
            self.generate_series_thumbnail(series_books, thumbnail)
            return True
        except Exception as ex:
            self.log.debug('Error creating book thumbnail: ' + str(ex))
            self.app_db_session.rollback()
            return False

    def update_series_thumbnail(self, series_books, thumbnail):
        thumbnail.generated_at = datetime.utcnow()

        try:
            self.app_db_session.commit()
            self.cache.delete_cache_file(thumbnail.filename, constants.CACHE_TYPE_THUMBNAILS)
            self.generate_series_thumbnail(series_books, thumbnail)
            return True
        except Exception as ex:
            self.log.debug('Error updating book thumbnail: ' + str(ex))
            self.app_db_session.rollback()
            return False

    def generate_series_thumbnail(self, series_books, thumbnail):
        # Get the last four books in the series based on series_index
        books = sorted(series_books, key=lambda b: float(b.series_index), reverse=True)[:4]

        top = 0
        left = 0
        width = 0
        height = 0
        with Image() as canvas:
            for book in books:
                if config.config_use_google_drive:
                    if not gdriveutils.is_gdrive_ready():
                        raise Exception('Google Drive is configured but not ready')

                    web_content_link = gdriveutils.get_cover_via_gdrive(book.path)
                    if not web_content_link:
                        raise Exception('Google Drive cover url not found')

                    stream = None
                    try:
                        stream = urlopen(web_content_link)
                        with Image(file=stream) as img:
                            # Use the first image in this set to determine the width and height to scale the
                            # other images in this set
                            if width == 0 or height == 0:
                                width = get_resize_width(thumbnail.resolution, img.width, img.height)
                                height = get_resize_height(thumbnail.resolution)
                                canvas.blank(width, height)

                            dimensions = get_best_fit(width, height, img.width, img.height)

                            # resize and crop the image
                            img.resize(width=int(dimensions['width']), height=int(dimensions['height']),
                                       filter='lanczos')
                            img.crop(width=int(width / 2.0), height=int(height / 2.0), gravity='center')

                            # add the image to the canvas
                            canvas.composite(img, left, top)

                    except Exception as ex:
                        self.log.debug('Error generating thumbnail file: ' + str(ex))
                        raise ex
                    finally:
                        if stream is not None:
                            stream.close()

                book_cover_filepath = os.path.join(config.config_calibre_dir, book.path, 'cover.jpg')
                if not os.path.isfile(book_cover_filepath):
                    raise Exception('Book cover file not found')

                with Image(filename=book_cover_filepath) as img:
                    # Use the first image in this set to determine the width and height to scale the
                    # other images in this set
                    if width == 0 or height == 0:
                        width = get_resize_width(thumbnail.resolution, img.width, img.height)
                        height = get_resize_height(thumbnail.resolution)
                        canvas.blank(width, height)

                    dimensions = get_best_fit(width, height, img.width, img.height)

                    # resize and crop the image
                    img.resize(width=int(dimensions['width']), height=int(dimensions['height']), filter='lanczos')
                    img.crop(width=int(width / 2.0), height=int(height / 2.0), gravity='center')

                    # add the image to the canvas
                    canvas.composite(img, left, top)

                # set the coordinates for the next iteration
                if left == 0 and top == 0:
                    left = int(width / 2.0)
                elif left == int(width / 2.0) and top == 0:
                    left = 0
                    top = int(height / 2.0)
                else:
                    left = int(width / 2.0)

            canvas.format = thumbnail.format
            filename = self.cache.get_cache_file_path(thumbnail.filename, constants.CACHE_TYPE_THUMBNAILS)
            canvas.save(filename=filename)

    @property
    def name(self):
        return N_('Cover Thumbnails')

    def __str__(self):
        return "GenerateSeriesThumbnails"

    @property
    def is_cancellable(self):
        return True


class TaskGenerateContentThumbnails(CalibreTask):
    def __init__(self, book_id=-1, task_message=''):
        super(TaskGenerateContentThumbnails, self).__init__(task_message)
        self.log = logger.create()
        self.book_id = book_id
        self.cache = fs.FileSystem()
        self.generated = 0
        self.skipped = 0
        self.failed = 0
        self._completed_books = self._book_count = 0
        # Bound first-time fingerprinting of already warm libraries per maintenance run.
        self._backfill_bytes = 4 * 1024 ** 3

    def run(self, worker_thread, *, guard=None):
        if self.stat in (STAT_CANCELLED, STAT_ENDED):
            return
        if not config.config_content_thumbs_enabled:
            self.self_cleanup = True
            self._handleSuccess()
            return

        self.message = 'Scanning Books'
        report("pages")
        books = self.get_books_with_comic_archives(self.book_id)
        self._book_count = count = len(books)
        report("pages", 0, count, "books")
        if not count:
            self.self_cleanup = True
            self._handleSuccess()
            return

        for index, book in enumerate(books):
            if guard:
                guard()
            if self.stat == STAT_CANCELLED:
                self.log.info('GenerateContentThumbnails task has been cancelled.')
                return
            if self.stat == STAT_ENDED:
                self.log.info('GenerateContentThumbnails task has been ended.')
                return

            try:
                generated, skipped, failed = self.create_book_content_thumbnails(book)
                self.generated += generated
                self.skipped += skipped
                self.failed += failed
            except Exception as ex:
                self.failed += 1
                self.log.debug('Error generating content thumbnails for book %s: %s', book.id, ex)

            if self.stat in (STAT_CANCELLED, STAT_ENDED):
                return
            self._completed_books = index + 1
            self.progress = self._completed_books / count
            report("pages", self._completed_books, count, "books",
                   generated=self.generated, skipped=self.skipped, failed=self.failed)
            self.message = N_(
                u'Generated %(generated)s content thumbnails, skipped %(skipped)s, failed %(failed)s',
                generated=self.generated,
                skipped=self.skipped,
                failed=self.failed
            )

        if self.stat in (STAT_CANCELLED, STAT_ENDED):
            return
        if self.failed:
            if self.generated or self.skipped:
                partial()
            self._handleError(self.message)
        else:
            self._handleSuccess()

    def get_books_with_comic_archives(self, book_id=-1):
        filter_exp = (db.Books.id == book_id) if book_id != -1 else True
        calibre_db = db.CalibreDB(expire_on_commit=False, init=True)
        try:
            rows = calibre_db.session.query(db.Books.id, db.Books.path, db.Data.name, db.Data.format) \
                .join(db.Data) \
                .filter(func.lower(db.Data.format).in_(('cbz', 'zip', 'cbr', 'rar', 'cbt', 'tar'))) \
                .filter(filter_exp) \
                .order_by(db.Books.id, db.Data.format) \
                .all()
            return self._books_from_archive_rows(rows)
        finally:
            calibre_db.session.close()

    @staticmethod
    def _books_from_archive_rows(rows):
        books = []
        by_id = {}
        for book_id, path, name, book_format in rows:
            book = by_id.get(book_id)
            if book is None:
                book = SimpleNamespace(id=book_id, path=path, data=[])
                by_id[book_id] = book
                books.append(book)
            book.data.append(SimpleNamespace(format=book_format, name=name))
        return books

    def create_book_content_thumbnails(self, book):
        row = (getattr(self, 'intake', None) or {}).get(book.id)
        check = ArchiveCheck(row) if row and row.get('check_archive') else None
        archive = self._first_reader_archive(book)
        if not archive or (check and (archive[1] not in ('cbz', 'zip') or row.get('fmt', archive[1]) != archive[1])):
            if check:
                row['archive'] = 'missing'
            return 0, 0, 1

        archive_path, fmt = archive
        if not check:
            self._source = archive_path, source_revision(archive_path)
            return self._generate_pages(book, fmt)
        source = None
        try:
            source = self._source = archive_path, source_revision(archive_path)
            if check.start(source[1]):
                return self._generate_pages(book, fmt, check)
        except zipfile.BadZipFile:
            row['archive'] = 'bad_zip'
        except OSError:
            row['archive'] = 'read_error'
        finally:
            if source:
                check.finish(source)
                checkpoint = getattr(self, 'intake_checkpoint', None)
                if checkpoint:
                    checkpoint(book.id)
        return 0, 0, 1

    def _generate_pages(self, book, fmt, check=None):
        archive_path = self._source[0]
        if check:
            image_names, extract, close_archive = self._open_archive(archive_path, fmt, check)
        else:
            image_names, extract, close_archive = self._open_archive(archive_path, fmt)
        try:
            if not image_names or source_revision(archive_path) != self._source[1]:
                return 0, 0, 1
            generated = skipped = failed = 0
            thumb_paths = []
            proof_path = None
            if fmt in ('cbz', 'zip'):
                proof_path = content_cache_file_path(self.cache, book.id, ARCHIVE_PROOF)
                previous = check_archive_move(proof_path, *self._source)
                if check:
                    check.fingerprint(self._source, previous)
                    if not check.check_extras():
                        return 0, 0, 1
            try:
                if read_cached_page_count(self.cache, book.id, archive_path) != len(image_names):
                    write_cached_page_count(self.cache, book.id, len(image_names), *self._source)
            except Exception as ex:
                failed += 1
                self.log.debug('Error writing content page count cache for book %s: %s', book.id, ex)
            for page_index, filename in enumerate(image_names, start=1):
                if self.stat in (STAT_CANCELLED, STAT_ENDED):
                    break
                report("pages", self._completed_books, self._book_count, "books",
                       page=page_index - 1, pages=len(image_names),
                       generated=self.generated + generated, skipped=self.skipped + skipped, failed=self.failed + failed)
                ext = filename.rpartition('.')[-1].lower()
                target_key = self._target_key(book.id, page_index, ext)
                legacy_key = legacy_content_thumb_key(book.id, page_index, CONTENT_THUMB_WIDTH, ext)
                _, _, cached_path = existing_content_cache(self.cache, book.id, target_key, legacy_key, archive_path)
                if cached_path and (not check or check.row['reused']):
                    thumb_paths.append(cached_path)
                    skipped += 1
                    continue
                target_path = cached_path or content_cache_file_path(self.cache, book.id, target_key)
                thumb_paths.append(target_path)
                try:
                    lock = nullcontext() if cached_path else thumbnail_lock(book.id, page_index, CONTENT_THUMB_WIDTH)
                    with lock, render_slots:
                        if cached_path or cache_file_is_current(target_path, archive_path):
                            if check:
                                check.check_page(page_index, extract, ext)
                            skipped += 1
                            continue
                        if source_revision(archive_path) != self._source[1]:
                            return generated, skipped, failed + 1
                        if check:
                            written = check.check_page(page_index, extract, ext, self._write_thumbnail, target_path)
                        else:
                            written = self._write_thumbnail(extract(page_index - 1), ext, target_path)
                        if written:
                            generated += 1
                        else:
                            failed += 1
                except Exception as ex:
                    failed += 1
                    self.log.debug(
                        'Error generating content thumbnail for book %s page %s: %s',
                        book.id,
                        page_index,
                        ex
                    )
            if not failed and generated + skipped == len(image_names) and self.stat not in (STAT_CANCELLED, STAT_ENDED):
                try:
                    if source_revision(archive_path) != self._source[1]:
                        return generated, skipped, 1
                    isolate_surplus_pages(self.cache, book.id, len(image_names), archive_path, self._source[1])
                except OSError as ex:
                    self.log.warning('Could not isolate surplus pages for book %s: %s', book.id, ex)
                    failed += 1
                if proof_path and not failed and (generated or 'pages' not in previous):
                    size = self._source[1][3]
                    if generated or previous or self._backfill_bytes > 0:
                        if not generated and not previous:
                            self._backfill_bytes -= size
                        record_archive_pages(proof_path, *self._source, previous, thumb_paths)
                if use_PIL and not failed:
                    try:
                        cache_page_layout(self.cache, book.id, thumb_paths, *self._source)
                    except Exception as ex:
                        # Optional hints must not turn a successful thumbnail job into a failure.
                        self.log.debug('Cannot cache gallery layout for book %s: %s', book.id, ex)
            return generated, skipped, failed
        finally:
            close_archive()

    def _first_reader_archive(self, book):
        formats = {item.format.lower(): item for item in book.data}
        for fmt in ('cbz', 'zip', 'cbr', 'rar', 'cbt', 'tar'):
            item = formats.get(fmt)
            if item:
                path = os.path.join(config.config_calibre_dir, book.path, item.name) + '.' + fmt
                if os.path.isfile(path):
                    return path, fmt
        alias_pairs = (('cbz', 'zip'), ('cbr', 'rar'), ('cbt', 'tar'))
        for reader_fmt, stored_fmt in alias_pairs:
            item = formats.get(stored_fmt)
            if item:
                path = os.path.join(config.config_calibre_dir, book.path, item.name) + '.' + stored_fmt
                if os.path.isfile(path):
                    return path, reader_fmt
        return None

    def _open_archive(self, archive_path, fmt, check=None):
        if fmt in ('cbz', 'zip'):
            zf = zipfile.ZipFile(archive_path)
            names = comic_page_names(zf.namelist())
            if check and not check.preflight(zf, names):
                names = []
            return names, lambda index: zf.read(names[index]), zf.close
        if fmt in ('cbt', 'tar'):
            tf = tarfile.open(archive_path)
            names = comic_page_names(tf.getnames())

            def extract(index):
                extracted = tf.extractfile(names[index])
                return extracted.read() if extracted else b''

            return names, extract, tf.close
        if fmt in ('cbr', 'rar'):
            import rarfile  # pylint: disable=import-outside-toplevel
            rarfile.UNRAR_TOOL = resolve_unrar_binary(config.config_rarfile_location)
            rf = rarfile.RarFile(archive_path)
            names = comic_page_names(rf.namelist())
            return names, lambda index: rf.read(names[index]), rf.close
        raise ValueError('Unsupported comic archive format {}'.format(fmt))

    def _target_key(self, book_id, page, ext):
        return content_thumb_key(book_id, page, CONTENT_THUMB_WIDTH, ext)

    def _write_thumbnail(self, raw, ext, target_path):
        if ext == 'avif':
            return self._write_avif_thumbnail(raw, target_path)
        return self._write_pillow_thumbnail(raw, target_path)

    def _publish(self, target_path, data):
        archive_path, revision = self._source
        if source_revision(archive_path) != revision:
            raise OSError('Archive changed during thumbnail generation')
        publish_thumbnail(target_path, data, archive_path, revision)
        return True

    def _write_avif_thumbnail(self, raw, target_path):
        return self._publish(target_path, magick_thumbnail(raw, CONTENT_THUMB_WIDTH, avif=True))

    def _write_pillow_thumbnail(self, raw, target_path):
        if not use_PIL:
            return self._write_magick_thumbnail(raw, target_path)
        try:
            with PILImage.open(BytesIO(raw)) as source:
                image = source.convert('RGB')
            ratio = CONTENT_THUMB_WIDTH / float(image.width or 1)
            height = max(1, int((image.height or 1) * ratio))
            output = BytesIO()
            image.resize((CONTENT_THUMB_WIDTH, height), PILImage.LANCZOS).save(
                output, format='JPEG', quality=80, optimize=True
            )
        except Exception as ex:
            self.log.debug('Error generating content thumbnail with Pillow: %s', type(ex).__name__)
            return self._write_magick_thumbnail(raw, target_path)
        return self._publish(target_path, output.getvalue())

    def _write_magick_thumbnail(self, raw, target_path):
        return self._publish(target_path, magick_thumbnail(raw, CONTENT_THUMB_WIDTH, avif=False))

    @property
    def name(self):
        return N_('Content Thumbnails')

    def __str__(self):
        if self.book_id > 0:
            return 'Generate Content Thumbnails for Book {}'.format(self.book_id)
        return 'Generate Content Thumbnails'

    @property
    def is_cancellable(self):
        return True


class TaskMigrateContentThumbnailCache(CalibreTask):
    def __init__(self, task_message=''):
        super(TaskMigrateContentThumbnailCache, self).__init__(task_message)
        self.log = logger.create()
        self.cache = fs.FileSystem()
        self.scanned = 0
        self.migrated = 0
        self.skipped = 0
        self.failed = 0

    def run(self, worker_thread):
        if self.stat in (STAT_CANCELLED, STAT_ENDED):
            return
        base_dir = self.cache.get_cache_dir(constants.CACHE_TYPE_CONTENT_THUMBS)
        candidates = []
        report("migrate")
        for root, dirs, files in os.walk(base_dir):
            if self.stat in (STAT_CANCELLED, STAT_ENDED):
                return
            if 'books' in dirs:
                dirs.remove('books')
            for filename in files:
                if parse_legacy_content_key(filename):
                    candidates.append(os.path.join(root, filename))

        count = len(candidates)
        report("migrate", 0, count, "files")
        if not count:
            self.self_cleanup = True
            mark_skipped()
            self._handleSuccess()
            return

        for index, source_path in enumerate(candidates, start=1):
            if self.stat == STAT_CANCELLED:
                self.log.info('MigrateContentThumbnailCache task has been cancelled.')
                return
            if self.stat == STAT_ENDED:
                self.log.info('MigrateContentThumbnailCache task has been ended.')
                return
            self.scanned += 1
            try:
                if self._migrate_file(source_path):
                    self.migrated += 1
                else:
                    self.skipped += 1
            except Exception as ex:
                self.failed += 1
                self.log.debug('Error migrating content thumbnail cache file %s: %s', source_path, ex)

            self.progress = index / count
            report("migrate", index, count, "files",
                   migrated=self.migrated, skipped=self.skipped, failed=self.failed)
            self.message = N_(
                u'Migrated %(migrated)s content thumbnails, skipped %(skipped)s, failed %(failed)s',
                migrated=self.migrated,
                skipped=self.skipped,
                failed=self.failed
            )

        if self.stat in (STAT_CANCELLED, STAT_ENDED):
            return
        if self.failed:
            if self.migrated or self.skipped:
                partial()
            self._handleError(self.message)
        else:
            self._handleSuccess()

    def _migrate_file(self, source_path):
        parsed = parse_legacy_content_key(os.path.basename(source_path))
        if not parsed:
            return False
        book_id, page, width, ext = parsed
        target_key = migrated_content_key(page, width, ext)
        target_path = os.path.join(content_book_dir(self.cache, book_id), target_key)
        if os.path.abspath(source_path) == os.path.abspath(target_path):
            return False
        if os.path.isfile(target_path):
            os.remove(source_path)
            return False
        os.replace(source_path, target_path)
        return True

    @property
    def name(self):
        return N_('Content Thumbnail Cache Migration')

    def __str__(self):
        return 'Migrate Content Thumbnail Cache'

    @property
    def is_cancellable(self):
        return True


class TaskClearCoverThumbnailCache(CalibreTask):
    def __init__(self, book_id, task_message=N_('Clearing cover thumbnail cache')):
        super(TaskClearCoverThumbnailCache, self).__init__(task_message)
        self.log = logger.create()
        self.book_id = book_id
        self.app_db_session = ub.get_new_session_instance()
        self.cache = fs.FileSystem()

    def run(self, worker_thread):
        report("clear_covers")
        if self.app_db_session:
            if self.book_id == 0:  # delete superfluous thumbnails
                calibre_db = db.CalibreDB(expire_on_commit=False, init=True)
                thumbnails = (calibre_db.session.query(ub.Thumbnail)
                              .join(db.Books, ub.Thumbnail.entity_id == db.Books.id, isouter=True)
                              .filter(ub.Thumbnail.type == constants.THUMBNAIL_TYPE_COVER)
                              .filter(db.Books.id.is_(None))
                              .all())
                calibre_db.session.close()
            elif self.book_id > 0:  # make sure single book is selected
                thumbnails = self.get_thumbnails_for_book(self.book_id)
            if self.book_id < 0:
                self.delete_all_thumbnails()
            else:
                failed = 0
                report("clear_covers", 0, len(thumbnails), "files")
                for index, thumbnail in enumerate(thumbnails, 1):
                    if not self.delete_thumbnail(thumbnail):
                        failed += 1
                    self.progress = index / len(thumbnails)
                    report("clear_covers", index, len(thumbnails), "files", removed=index - failed, failed=failed)
                if failed:
                    if failed < len(thumbnails):
                        partial()
                    self._handleError('Cover thumbnail deletions failed: {}'.format(failed))
        if not self.error:
            self._handleSuccess()
        self.app_db_session.remove()

    def get_thumbnails_for_book(self, book_id):
        return self.app_db_session \
            .query(ub.Thumbnail) \
            .filter(ub.Thumbnail.type == constants.THUMBNAIL_TYPE_COVER) \
            .filter(ub.Thumbnail.entity_id == book_id) \
            .all()

    def delete_thumbnail(self, thumbnail):
        try:
            self.cache.delete_cache_file(thumbnail.filename + '.webp', constants.CACHE_TYPE_THUMBNAILS)
            self.cache.delete_cache_file(thumbnail.filename, constants.CACHE_TYPE_THUMBNAILS)
            self.app_db_session \
                .query(ub.Thumbnail) \
                .filter(ub.Thumbnail.type == constants.THUMBNAIL_TYPE_COVER) \
                .filter(ub.Thumbnail.id == thumbnail.id) \
                .delete()
            self.app_db_session.commit()
            return True
        except Exception as ex:
            self.app_db_session.rollback()
            self.log.debug('Error deleting book thumbnail: ' + str(ex))
            return False

    def delete_all_thumbnails(self):
        try:
            self.app_db_session.query(ub.Thumbnail).filter(ub.Thumbnail.type == constants.THUMBNAIL_TYPE_COVER).delete()
            self.app_db_session.commit()
            self.cache.delete_cache_dir(constants.CACHE_TYPE_THUMBNAILS)
        except Exception as ex:
            self.log.debug('Error deleting thumbnail directory: ' + str(ex))
            self._handleError('Error deleting thumbnail directory: ' + str(ex))

    @property
    def name(self):
        return N_('Cover Thumbnails')

    # needed for logging
    def __str__(self):
        if self.book_id > 0:
            return "Replace/Delete Cover Thumbnails for book " + str(self.book_id)
        else:
            return "Delete Thumbnail cache directory"

    @property
    def is_cancellable(self):
        return False
