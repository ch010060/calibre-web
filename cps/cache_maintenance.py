"""Read-only inventory and explicitly approved reclamation of derived thumbnails."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import re
import stat

from . import constants
from .cover_cache import current_cover_file
from .content_thumbs import content_thumb_key, existing_content_cache, legacy_content_thumb_key
from .database_maintenance import MaintenanceError, _catalog_stamp, _connect, _identity, _verify
from .library_history import known_ids, remember_ids
from .tasks.thumbnail import TaskGenerateContentThumbnails, CONTENT_THUMB_WIDTH, get_resize_height

_PAGE = re.compile(r"(?:v2[sn]_)?p[0-9]{6,}(?:_w[0-9]+)?\.(?:jpg|jpeg|png|gif|webp|avif)")
_COVER = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\.jpg")


class _ReadCache:
    """Unlike FileSystem, a scan must not create the directories it visits."""
    def __init__(self, root):
        self.root = root

    def get_cache_dir(self, kind):
        return str(self.root / kind)

    def get_cache_file_path(self, name, kind):
        return str(self.root / kind / name[:2] / name)


def _dirs(parent):
    if not parent.exists():
        return
    with os.scandir(parent) as entries:
        for item in entries:
            if item.is_dir(follow_symlinks=False):
                yield Path(item.path)


def _entries(folder):
    # Fingerprint one book at a time. Never keep a million file names in a task.
    if folder.resolve(strict=True) != folder:
        raise MaintenanceError("changed")
    files = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name != "_page_count.txt" and not _PAGE.fullmatch(entry.name):
                continue
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                files[entry.name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    digest = sha256(repr(sorted(files.items())).encode()).digest()
    return files, digest


def _inventory(connection, root, live, known, *, unknown_ids=None):
    content = root / constants.CACHE_TYPE_CONTENT_THUMBS / "books"
    covers = root / constants.CACHE_TYPE_THUMBNAILS
    for folder in (covers, content):
        if folder.resolve() != folder:
            raise MaintenanceError("library")
    sizes = Counter(cover_files=0, content_files=0, bytes=0)
    directories, records, unknown = {}, {}, set()
    registered = connection.execute("SELECT id, entity_id, filename, type, uuid FROM thumbnail").fetchall()
    references = Counter(row[2] for row in registered)
    for row, bid, name, kind, uid in registered:
        if kind != constants.THUMBNAIL_TYPE_COVER or bid in live:
            continue
        if (bid not in known or not _COVER.fullmatch(name or "") or name != str(uid) + ".jpg"
                or references[name] != 1):
            unknown.add(bid)
            continue
        path = covers / name[:2] / name
        if path.resolve() != path:
            raise MaintenanceError("changed")
        signature = None
        if path.exists():
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise MaintenanceError("changed")
            signature = info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
            sizes["cover_files"] += 1
            sizes["bytes"] += info.st_size
        records[row] = bid, path, signature
    for shard in _dirs(content):
        if not shard.name.isdecimal():
            continue
        for folder in _dirs(shard):
            if not folder.name.isdecimal():
                continue
            bid = int(folder.name)
            if bid in live or str(bid) != folder.name or shard.name != format(bid // 1000, "03d"):
                continue
            if bid not in known:
                unknown.add(bid)
                continue
            files, digest = _entries(folder)
            if files:
                directories[folder] = digest
                sizes["content_files"] += len(files)
                sizes["bytes"] += sum(item[2] for item in files.values())
    if unknown_ids is not None:
        unknown_ids.update(unknown)
    sizes.update(unknown=len(unknown), cover_rows=len(records), content_books=len(directories))
    return dict(sizes), (directories, records)


def _coverage(connection, cache, library):
    from PIL import Image
    result = Counter(covers=0, missing_covers=0, bad_sources=0, pages=0, missing_pages=0, bad_archives=0)
    existing = {}
    for bid, resolution, name in connection.execute(
            "SELECT entity_id, resolution, filename FROM thumbnail WHERE type=?",
            (constants.THUMBNAIL_TYPE_COVER,)):
        if _COVER.fullmatch(name or ""):
            path = Path(cache.get_cache_file_path(name, constants.CACHE_TYPE_THUMBNAILS))
            try:
                existing.setdefault(bid, {})[resolution] = path.stat()
            except FileNotFoundError:
                continue
    for bid, folder in connection.execute("SELECT id, path FROM catalog.books WHERE has_cover=1"):
        try:
            source = library / folder / "cover.jpg"
            stamp = source.stat()
            with Image.open(source) as img:
                height = img.height
        except (OSError, ValueError, Image.DecompressionBombError):
            result["bad_sources"] += 1
            continue
        required = {size for size in (1, 2, 3) if height > get_resize_height(size)}
        result["covers"] += len(required)
        available = existing.get(bid, {})
        result["missing_covers"] += sum(
            size not in available or not current_cover_file(stamp, available[size]) for size in required)
    task = TaskGenerateContentThumbnails()
    rows = connection.execute(
        "SELECT b.id, b.path, d.name, d.format FROM catalog.books b JOIN catalog.data d ON b.id=d.book "
        "WHERE upper(d.format) IN ('CBZ','ZIP','CBR','RAR','CBT','TAR')")
    for book in task._books_from_archive_rows(rows):
        try:
            archive = task._first_reader_archive(book)
            if not archive:
                result["bad_archives"] += 1
                continue
            names, _, close = task._open_archive(*archive)
            try:
                if not names:
                    result["bad_archives"] += 1
                result["pages"] += len(names)
                for page, name in enumerate(names, 1):
                    ext = name.rpartition(".")[-1].lower()
                    key = content_thumb_key(book.id, page, CONTENT_THUMB_WIDTH, ext)
                    legacy = legacy_content_thumb_key(book.id, page, CONTENT_THUMB_WIDTH, ext)
                    if not existing_content_cache(cache, book.id, key, legacy, archive[0])[2]:
                        result["missing_pages"] += 1
            finally:
                close()
        except Exception:
            result["bad_archives"] += 1
    return dict(result)


def _remove(connection, plan, check):
    directories, records = plan
    for folder, expected in directories.items():
        check()
        files, digest = _entries(folder)
        if digest != expected:
            raise MaintenanceError("changed")
        for name, signature in files.items():
            path = folder / name
            info = path.lstat()
            if signature != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
                raise MaintenanceError("changed")
            path.unlink()
        if not any(folder.iterdir()):
            folder.rmdir()
    # Reserve app.db only for the small final batch of cover records.
    for row, (bid, path, signature) in records.items():
        check()
        changed = connection.execute(
            "DELETE FROM thumbnail WHERE id=? AND entity_id=? AND filename=? AND type=? "
            "AND (SELECT count(*) FROM thumbnail WHERE filename=?)=1",
            (row, bid, path.name, constants.THUMBNAIL_TYPE_COVER, path.name))
        if changed.rowcount != 1 or path.resolve() != path:
            raise MaintenanceError("changed")
        if signature:
            info = path.lstat()
            if signature != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
                raise MaintenanceError("changed")
            path.unlink()


def maintain_cache(app_path, library_path, expected, cache_dir, approved=None, scheduled=False):
    if not all((app_path, library_path, expected, cache_dir)):
        raise MaintenanceError("library")
    app = Path(app_path).resolve(strict=True)
    catalog = (Path(library_path) / "metadata.db").resolve(strict=True)
    root = Path(cache_dir).absolute()
    if root.resolve() != root or root in catalog.parents or catalog.parent in root.parents:
        raise MaintenanceError("library")
    stamp = _catalog_stamp(catalog)

    def check():
        if _catalog_stamp(catalog) != stamp:
            raise MaintenanceError("changed")

    known = known_ids(app, expected)
    with closing(_connect(app, write=approved is not None)) as connection, connection:
        connection.execute("ATTACH DATABASE ? AS catalog", (catalog.as_uri() + "?mode=ro",))
        if not _identity(connection, catalog, expected):
            raise MaintenanceError("empty")
        _verify(connection, "catalog")
        live = {row[0] for row in connection.execute("SELECT id FROM catalog.books")}
        result, candidates = _inventory(connection, root, live, known)
        result["books"] = len(live)
        plan = (expected, catalog, stamp, root, candidates)
        if scheduled:
            check()
            remember_ids(app, expected, live)
        elif approved is None:
            result.update(_coverage(connection, _ReadCache(root), catalog.parent))
        else:
            if approved != plan or not any(candidates):
                raise MaintenanceError("changed")
            _remove(connection, candidates, check)
            _, remaining = _inventory(connection, root, live, known)
            if any(remaining):
                raise MaintenanceError("changed")
            result["removed"] = result["cover_files"] + result["content_files"]
        check()
        if _identity(connection, catalog, expected) != len(live):
            raise MaintenanceError("changed")
        return result, plan if any(candidates) and approved is None else None
