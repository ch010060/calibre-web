# -*- coding: utf-8 -*-

import os
import re

from . import constants

try:
    from natsort import natsorted as sort
except ImportError:
    sort = sorted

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
    return 'p{:06d}_w{}.{}'.format(page, width, out_ext)


def legacy_content_thumb_key(book_id, page, width, source_ext):
    return 'content_b{}_p{}_w{}.{}'.format(book_id, page, width, content_thumb_extension(source_ext))


def content_original_key(book_id, page, source_ext):
    return 'p{:06d}.{}'.format(page, source_ext)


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


def read_cached_page_count(cache, book_id, archive_path=None):
    path = content_page_count_path(cache, book_id)
    if not os.path.isfile(path):
        return None
    if archive_path and os.path.isfile(archive_path) and os.path.getmtime(path) < os.path.getmtime(archive_path):
        return None
    try:
        with open(path, 'r', encoding='ascii') as count_file:
            return int(count_file.read().strip())
    except Exception:
        return None


def write_cached_page_count(cache, book_id, count):
    path = content_page_count_path(cache, book_id)
    tmp_path = '{}.tmp'.format(path)
    with open(tmp_path, 'w', encoding='ascii') as count_file:
        count_file.write(str(int(count)))
    os.replace(tmp_path, path)
    return path


def existing_content_cache(cache, book_id, key, legacy_key=None):
    path = os.path.join(content_book_dir(cache, book_id, create=False), key)
    if os.path.isfile(path):
        return key, content_book_dir(cache, book_id, create=False), path
    if legacy_key:
        legacy_path = cache.get_cache_file_path(legacy_key, constants.CACHE_TYPE_CONTENT_THUMBS)
        if os.path.isfile(legacy_path):
            return legacy_key, cache.get_cache_file_dir(legacy_key, constants.CACHE_TYPE_CONTENT_THUMBS), legacy_path
    return None, None, None
