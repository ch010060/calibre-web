"""Per-book CBZ intake evidence, collected only by the maintenance worker."""

import shutil
import subprocess
import zipfile
from io import BytesIO

from .. import content_thumbs


def _comparison(expected, actual):
    if expected is None:
        return 'unknown'
    return 'ok' if expected == actual else 'mismatch'


def _zip_error(error):
    return 'crc' if 'CRC' in str(error) else 'bad_zip'


def _decode(raw, ext):
    """Cached thumbnails do not prove the original image is still decodable."""
    if ext != 'avif':
        try:
            from PIL import Image
            with Image.open(BytesIO(raw)) as image:
                image.load()
            return
        except (ImportError, OSError):
            pass
    magick = shutil.which('magick')
    if not magick:
        raise ValueError('No decoder for source page')
    subprocess.run([magick, 'avif:-' if ext == 'avif' else '-', 'null:'], input=raw,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=True)


class ArchiveCheck:
    def __init__(self, row):
        self.row = row
        for field in ('bad_page', 'sha256', 'pages', 'size'):
            row.pop(field, None)
        row.update(archive='incomplete', checked_pages=0, reused=False,
                   pages_status='unknown', size_status='unknown')

    def start(self, revision):
        row = self.row
        row.update(size=revision[3], size_status=_comparison(row.get('expected_size'), revision[3]))
        if row.get('revision') is not None and tuple(row['revision']) != revision:
            row['archive'] = 'changed'
            return False
        return True

    def preflight(self, archive, names):
        row = self.row
        self.archive = archive
        self.extras = []
        row.update(pages=len(names), pages_status=_comparison(row.get('expected_pages'), len(names)))
        if not names:
            row['archive'] = 'empty'
            return False
        seen = set()
        for page, name in enumerate(names, 1):
            if name in seen:
                row.update(archive='duplicate', bad_page=page)
                return False
            seen.add(name)
            if archive.getinfo(name).flag_bits & 1:
                row.update(archive='encrypted', bad_page=page)
                return False
        pages = set(names)
        for info in archive.infolist():
            if info.is_dir() or info.filename in pages:
                continue
            if info.flag_bits & 1 or info.filename in seen:
                row['archive'] = 'encrypted' if info.flag_bits & 1 else 'duplicate'
                return False
            seen.add(info.filename)
            self.extras.append(info)
        return True

    def check_extras(self):
        """Verify e.g. ComicInfo.xml without loading arbitrary files into RAM."""
        if not self.row['reused']:
            try:
                for info in self.extras:
                    with self.archive.open(info) as stream:
                        while stream.read(1024 * 1024):
                            pass
            except zipfile.BadZipFile as ex:
                self.row['archive'] = _zip_error(ex)
                return False
            except Exception:
                self.row['archive'] = 'read_error'
                return False
        return True

    def fingerprint(self, source, previous):
        # The current thumbnail proof could have been refreshed since the last
        # intake run. Only matching previously accepted bytes can skip the check.
        if not previous:
            previous['sha256'] = content_thumbs._archive_digest(*source)
        digest = previous['sha256']
        self.row['reused'] = bool(self.row.get('move') and self.row.get('previous_sha256') == digest)
        self.digest = digest

    def check_page(self, page, extract, ext, write=None, target=None):
        """Read once. For uncached pages the existing renderer decodes the image."""
        if not write and self.row['reused']:
            return True
        failure = 'read_error'
        try:
            raw = extract(page - 1)
            failure = 'decode'
            if write:
                if not write(raw, ext, target):
                    self.row.setdefault('bad_page', page)
                    return False
            else:
                _decode(raw, ext)
            self.row['checked_pages'] += 1
            return True
        except Exception as ex:
            if 'bad_page' not in self.row:
                if isinstance(ex, zipfile.BadZipFile):
                    failure = _zip_error(ex)
                elif failure == 'decode' and ((isinstance(ex, OSError) and ex.errno is not None)
                                              or isinstance(ex, subprocess.TimeoutExpired)):
                    # A failed cache publication or unavailable tool can be retried.
                    failure = 'incomplete'
                self.row.update(archive=failure, bad_page=page)
            raise

    def finish(self, source):
        row = self.row
        try:
            if content_thumbs.source_revision(source[0]) != source[1]:
                row['archive'] = 'changed'
            elif (row['archive'] == 'incomplete' and 'bad_page' not in row and row.get('pages')
                  and (row['reused'] or row['checked_pages'] == row['pages'])):
                row.update(archive='ok', sha256=self.digest)
        except OSError:
            row['archive'] = 'changed'
