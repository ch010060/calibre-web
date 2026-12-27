# -*- coding: utf-8 -*-

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

from . import constants

try:
    from natsort import natsorted as sort
except ImportError:
    sort = sorted

# Page numbers depend on both metadata filtering and the optional natural sorter.
PAGE_ORDER_VERSION = 'v2s' if sort is sorted else 'v2n'
PAGE_LAYOUT_FILE = '_page_layout.txt'
ARCHIVE_PROOF = '_cbz_v1.json'
PAGE_METADATA_FILES = frozenset(('_page_count.txt', PAGE_LAYOUT_FILE, ARCHIVE_PROOF))

# Share the same lock between the HTTP renderer and the scheduled cache job.
# Stripes bound lock storage independently of library size.
_thumbnail_locks = tuple(threading.Lock() for _ in range(128))
_proof_lock = threading.Lock()
render_slots = threading.BoundedSemaphore(3)
_preview_lock = threading.Lock()
_previews = OrderedDict()
_PREVIEW_COUNT = 128
_PREVIEW_MAX_BYTES = 256 * 1024


def thumbnail_lock(book_id, page, width):
    return _thumbnail_locks[hash((book_id, page, width)) % len(_thumbnail_locks)]


def preview_key(archive_path, book_id, page, width):
    """In-memory previews are specific to the archive revision and page ordering."""
    if not archive_path or width == 160:
        return None
    try:
        revision = source_revision(archive_path)
    except OSError:
        return None
    return archive_path, revision, PAGE_ORDER_VERSION, book_id, page, width


def cached_preview(key):
    with _preview_lock:
        if key in _previews:
            _previews.move_to_end(key)
            return _previews[key]
    return None


def remember_preview(key, data, mimetype):
    """Limit compressed preview payloads to 32 MiB per process."""
    if key is None or len(data) > _PREVIEW_MAX_BYTES:
        return
    with _preview_lock:
        _previews[key] = data, mimetype
        _previews.move_to_end(key)
        if len(_previews) > _PREVIEW_COUNT:
            _previews.popitem(last=False)


def magick_thumbnail(raw, width, avif):
    """Keep the original resize and encoder settings while avoiding source-file copies."""
    magick = shutil.which('magick')
    if not magick:
        raise FileNotFoundError('ImageMagick not found')
    result = subprocess.run(
        [magick, 'avif:-' if avif else '-', '-auto-orient', '-resize', '{}x'.format(width),
         '-quality', '75' if avif else '80', 'webp:-' if avif else 'jpeg:-'],
        input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=20 if avif else 30,
    )
    if not result.stdout:
        raise ValueError('ImageMagick returned no thumbnail')
    return result.stdout


def publish_thumbnail(path, data, source=None, revision=None):
    """Do not expose partially written thumbnails to concurrent readers."""
    with tempfile.TemporaryDirectory(dir=os.path.dirname(path)) as directory:
        staged = os.path.join(directory, 'thumbnail')
        with open(staged, 'wb') as output:
            output.write(data)
        if source is not None and source_revision(source) != revision:
            raise OSError('Source changed during publication')
        os.replace(staged, path)


PAGE_MIMETYPES = {
    'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png',
    'gif': 'image/gif', 'webp': 'image/webp', 'avif': 'image/avif',
}


def comic_page_names(entries):
    """Filter before assigning page indices so metadata never offsets the extracted page."""
    return sort([name for name in entries if name.rpartition('.')[-1].lower() in PAGE_MIMETYPES])


LEGACY_CONTENT_RE = re.compile(r'^(?:[0-9a-f]{2}_)?content_b(\d+)_p(\d+)(?:_w(\d+))?\.([A-Za-z0-9]+)$')


def content_thumb_extension(source_ext):
    return 'webp' if source_ext == 'avif' else 'jpg'


def content_book_dir(cache, book_id, create=True):
    base = cache.get_cache_dir(constants.CACHE_TYPE_CONTENT_THUMBS)
    path = os.path.join(base, 'books', '{:03d}'.format(book_id // 1000), str(book_id))
    if create and not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
    return path


def content_thumb_key(book_id, page, width, source_ext):
    out_ext = content_thumb_extension(source_ext)
    return '{}_p{:06d}_w{}.{}'.format(PAGE_ORDER_VERSION, page, width, out_ext)


def legacy_content_thumb_key(book_id, page, width, source_ext):
    return 'content_b{}_p{}_w{}.{}'.format(book_id, page, width, content_thumb_extension(source_ext))


def content_original_key(book_id, page, source_ext):
    return '{}_p{:06d}.{}'.format(PAGE_ORDER_VERSION, page, source_ext)


def legacy_content_original_key(book_id, page, source_ext):
    return 'content_b{}_p{}.{}'.format(book_id, page, source_ext)


def migrated_content_key(page, width, ext):
    if width:
        return 'p{:06d}_w{}.{}'.format(page, width, ext)
    return 'p{:06d}.{}'.format(page, ext)


def parse_legacy_content_key(filename):
    match = LEGACY_CONTENT_RE.match(filename)
    if not match:
        return None
    book_id, page, width, ext = match.groups()
    return int(book_id), int(page), int(width) if width else None, ext.lower()


def content_cache_file_path(cache, book_id, key):
    return os.path.join(content_book_dir(cache, book_id), key)


def content_page_count_path(cache, book_id):
    return os.path.join(content_book_dir(cache, book_id), '_page_count.txt')


def source_revision(path):
    """Detect a replacement, including a renamed file, during expensive conversion."""
    entry = os.stat(path)
    return entry.st_dev, entry.st_ino, entry.st_mtime_ns, entry.st_size, entry.st_ctime_ns


def archive_version(path):
    """Use the same archive identity in the gallery, reader and thumbnail manifest."""
    try:
        revision = source_revision(path) if path else None
    except OSError:
        revision = None
    if revision is None:
        return None
    return hashlib.sha256(repr(revision).encode('ascii')).hexdigest()[:24]


@lru_cache(maxsize=128)
def _layout_matches(path, stamp, revision):
    # Older libraries already have versioned layouts while SHA backfill is pending.
    version = hashlib.sha256(repr(revision).encode('ascii')).hexdigest()[:24]
    with open(path, 'rb') as stream:
        header = stream.read(64).partition(b':')[0]
    return header == (PAGE_ORDER_VERSION + '-' + version).encode('ascii')


def _layout_conflict(directory, revision, *, on_demand=False):
    layout = os.path.join(directory, PAGE_LAYOUT_FILE)
    try:
        stamp = source_revision(layout)
    except FileNotFoundError:
        return False
    return (on_demand or revision[4] <= stamp[2]) and not _layout_matches(layout, stamp, revision)


def can_warm_page(path, revision):
    """Don't overwrite an unverified older edition during an intervening HTTP request."""
    if not revision:
        return True
    directory = os.path.dirname(path)
    proof = _proof(os.path.join(directory, ARCHIVE_PROOF))
    if proof:
        return proof.get('revision') == list(revision) or (
            '_w160.' in os.path.basename(path) and revision[4] > proof['published'])
    return not _layout_conflict(directory, revision, on_demand=True)


def cache_file_is_current(path, archive_path=None):
    try:
        entry = os.stat(path)
        if not stat.S_ISREG(entry.st_mode) or not entry.st_size:
            return False
        if not archive_path:
            return True
        # Calibre can preserve the original mtime when importing a replacement.
        revision = source_revision(archive_path)
        fresh = entry.st_mtime_ns >= max(revision[2], revision[4])
        if not os.fspath(archive_path).lower().endswith(('.cbz', '.zip')):
            return fresh
        directory, name = os.path.split(path)
        proof = _proof(os.path.join(directory, ARCHIVE_PROOF))
        if not proof:
            return fresh and not _layout_conflict(directory, revision)
        if name != '_page_count.txt' and '_w160.' not in name:
            return False  # Legacy originals and larger previews have no per-page proof.
        if proof.get('revision') != list(revision):
            # A previously imported archive can be older than every page of the
            # wrong edition. Only a later replacement can have warmed new pages.
            return fresh and revision[4] > proof['published']
        if '_w160.' in name:
            # An HTTP request may have replaced one page between two selections.
            return proof['pages'].get(name) == [entry.st_dev, entry.st_ino, entry.st_mtime_ns,
                                                entry.st_size, entry.st_ctime_ns]
        return fresh
    except OSError:
        return False


def read_cached_page_count(cache, book_id, archive_path=None):
    path = content_page_count_path(cache, book_id)
    if not cache_file_is_current(path, archive_path if archive_path and os.path.isfile(archive_path) else None):
        return None
    try:
        with open(path, 'r', encoding='ascii') as count_file:
            return int(count_file.read().strip())
    except Exception:
        return None


def write_cached_page_count(cache, book_id, count, source=None, revision=None, *, on_demand=False):
    path = content_page_count_path(cache, book_id)
    if on_demand and not can_warm_page(path, revision):
        return None
    publish_thumbnail(path, str(int(count)).encode('ascii'), source, revision)
    return path


def read_cached_page_layout(cache, book_id, archive_path):
    """One immutable orientation hint per page. Never open the archive or thumbnails on a gallery request."""
    version = archive_version(archive_path)
    if not version:
        return ''
    path = os.path.join(content_book_dir(cache, book_id, create=False), PAGE_LAYOUT_FILE)
    try:
        with open(path, 'r', encoding='ascii') as layout:
            header, _, bits = layout.read().partition(':')
    except (OSError, UnicodeError):
        return ''
    if header != PAGE_ORDER_VERSION + '-' + version or not re.fullmatch('[01]+', bits):
        return ''
    return bits


def cache_page_layout(cache, book_id, paths, archive_path, revision):
    """Build once per edition from the actual images selected by the thumbnail job."""
    if len(read_cached_page_layout(cache, book_id, archive_path)) == len(paths):
        return
    from PIL import Image
    bits = []
    for path in paths:
        with Image.open(path, formats=('JPEG', 'WEBP')) as image:
            bits.append('1' if image.width > image.height else '0')
    version = archive_version(archive_path)
    if not version:
        return
    header = PAGE_ORDER_VERSION + '-' + version
    target = content_cache_file_path(cache, book_id, PAGE_LAYOUT_FILE)
    publish_thumbnail(target, (header + ':' + ''.join(bits)).encode('ascii'), archive_path, revision)


@lru_cache(maxsize=1024)
def _legacy_order_matches(archive_path, revision):
    """Check an old cache once per archive revision, without decompressing any pages."""
    ext = os.path.splitext(archive_path)[1].lower()
    if ext in ('.cbz', '.zip'):
        with zipfile.ZipFile(archive_path) as archive:
            names = archive.namelist()
    elif ext in ('.cbt', '.tar'):
        with tarfile.open(archive_path) as archive:
            names = archive.getnames()
    elif ext in ('.cbr', '.rar'):
        import rarfile
        try:
            with rarfile.RarFile(archive_path) as archive:
                names = archive.namelist()
        except rarfile.Error:
            return False
    else:
        return False
    # Old jobs indexed all files lexically. On-demand extraction used sort()
    # on all files. Both must select the same entries as the new page list.
    files = [name for name in names if not name.endswith('/')]
    pages = comic_page_names(files)
    return sorted(files)[:len(pages)] == pages and sort(files)[:len(pages)] == pages


def _archive_digest(path, revision):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    if source_revision(path) != revision:
        raise OSError('Archive changed during fingerprinting')
    return digest.hexdigest()


@lru_cache(maxsize=128)
def _read_proof(path, stamp):
    with open(path, encoding='ascii') as stream:
        data = json.load(stream)
    if (not isinstance(data, dict) or not isinstance(data.get('pages'), dict)
            or not re.fullmatch('[0-9a-f]{64}', str(data.get('sha256')))
            or data.get('order') != PAGE_ORDER_VERSION or source_revision(path) != stamp):
        raise ValueError('Invalid thumbnail proof')
    data['published'] = stamp[2]
    return data


def _proof(path):
    try:
        return _read_proof(path, source_revision(path))
    except (OSError, ValueError, RecursionError):
        return {}


def _save_proof(path, archive, revision, digest, pages):
    data = dict(order=PAGE_ORDER_VERSION, revision=revision, sha256=digest, pages=pages)
    publish_thumbnail(path, json.dumps(data, separators=(',', ':')).encode('ascii'), archive, revision)


def check_archive_move(path, archive, revision):
    """Worker only. Rebind exactly the thumbnails recorded for identical archive bytes."""
    previous = _proof(path)
    if not previous or previous.get('revision') == list(revision):
        return previous
    digest = _archive_digest(archive, revision)
    if previous['sha256'] == digest:
        _save_proof(path, archive, revision, digest, previous['pages'])
        return previous
    return {'sha256': digest}


def record_archive_pages(path, archive, revision, previous, paths):
    digest = previous.get('sha256') or _archive_digest(archive, revision)
    with _proof_lock:
        pages = {os.path.basename(p): source_revision(p) for p in paths
                 if os.path.dirname(p) == os.path.dirname(path)}
        _save_proof(path, archive, revision, digest, pages)


def record_warmed_page(path, archive, revision):
    """Called under the page lock. Concurrent repairs share one archive proof."""
    if not revision:
        return
    proof_path = os.path.join(os.path.dirname(path), ARCHIVE_PROOF)
    with _proof_lock:
        proof = _proof(proof_path)
        if proof.get('revision') == list(revision):
            pages = proof['pages'].copy()
            pages[os.path.basename(path)] = source_revision(path)
            _save_proof(proof_path, archive, revision, proof['sha256'], pages)


def existing_content_cache(cache, book_id, key, legacy_key=None, archive_path=None):
    directory = content_book_dir(cache, book_id, create=False)
    path = os.path.join(directory, key)
    if cache_file_is_current(path, archive_path):
        return key, directory, path
    if not archive_path or not legacy_key:
        return None, None, None
    old_key = key.partition('_')[2]
    old_path = os.path.join(directory, old_key)
    if not cache_file_is_current(old_path, archive_path):
        old_key = legacy_key
        old_path = cache.get_cache_file_path(legacy_key, constants.CACHE_TYPE_CONTENT_THUMBS)
        if not cache_file_is_current(old_path, archive_path):
            return None, None, None
        try:
            if os.fspath(archive_path).lower().endswith(('.cbz', '.zip')) and (
                    _proof(os.path.join(directory, ARCHIVE_PROOF))
                    or _layout_conflict(directory, source_revision(archive_path))):
                return None, None, None
        except OSError:
            return None, None, None
    try:
        if _legacy_order_matches(archive_path, source_revision(archive_path)):
            return old_key, os.path.dirname(old_path), old_path
    except (OSError, zipfile.BadZipFile, tarfile.TarError, ImportError):
        pass
    return None, None, None


_CACHED_PAGE = re.compile(r'(?:v2[sn]_)?p([0-9]{6,10})(?:_w([0-9]{1,4}))?\.(?:jpg|jpeg|png|gif|webp|avif)')


def isolate_surplus_pages(cache, book_id, count, archive_path, revision):
    """Retain out-of-range files for recovery only after a successful regeneration."""
    base = Path(cache.get_cache_dir(constants.CACHE_TYPE_CONTENT_THUMBS))
    root = base.parent.resolve()
    directory = root / Path(content_book_dir(cache, book_id, create=False)).relative_to(base.parent)
    if not count or not directory.is_dir():
        return
    if directory.resolve() != directory:
        raise OSError("Unexpected content cache directory")
    destination = None
    for path in directory.iterdir():
        match = _CACHED_PAGE.fullmatch(path.name)
        if not match or int(match[1]) <= count:
            continue
        with thumbnail_lock(book_id, int(match[1]), int(match[2] or 0)):
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            if destination is None:
                recovery = root / 'recovered-legacy' / str(book_id)
                if recovery.resolve() != recovery:
                    raise OSError("Unexpected recovery directory")
                recovery.mkdir(mode=0o700, parents=True, exist_ok=True)
                destination = Path(tempfile.mkdtemp(prefix='trim-', dir=str(recovery)))
            if source_revision(archive_path) != revision:
                raise OSError("Archive changed while checking surplus pages")
            path.rename(destination / path.name)
