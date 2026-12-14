import os
import sys
import tempfile
import zipfile
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cps

cps.cli_param.init()

from cps import config, config_sql, fs
from cps.content_thumbs import content_book_dir, content_page_count_path, content_thumb_key, \
    legacy_content_thumb_key, parse_legacy_content_key
from cps.tasks.thumbnail import TaskGenerateContentThumbnails, TaskMigrateContentThumbnailCache


def make_jpeg(width=40, height=60):
    buffer = BytesIO()
    image = Image.new("RGB", (width, height), (20, 80, 140))
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def make_book(book_id, rel_path, archive_name):
    return SimpleNamespace(
        id=book_id,
        path=rel_path,
        data=[SimpleNamespace(format="cbz", name=archive_name)],
    )


def test_parallel_thumbnail_requests_can_create_the_same_directories():
    with tempfile.TemporaryDirectory() as root, patch.object(fs.FileSystem, "_cache_dir", root):
        cache = fs.FileSystem()
        expected = cache.get_cache_file_dir("ab.jpg", "content_thumbs")
        # Simulate a second request that checked the paths before the first created them.
        with patch.object(fs, "isdir", return_value=False):
            assert cache.get_cache_file_dir("ab.jpg", "content_thumbs") == expected


def test_unrar_tool_prefers_valid_override_and_recovers_after_migration():
    with patch.object(config_sql, "autodetect_unrar_binary", return_value="/usr/local/bin/unrar") as detect:
        assert config_sql.resolve_unrar_binary(sys.executable) == sys.executable
        detect.assert_not_called()
        assert config_sql.resolve_unrar_binary(None) == "/usr/local/bin/unrar"
        assert config_sql.resolve_unrar_binary("/missing/unrar") == "/usr/local/bin/unrar"
        detect.return_value = ""
        assert config_sql.resolve_unrar_binary("") == "unrar"


def test_unrar_autodetection_on_mac_without_homebrew_on_path():
    with patch.object(sys, "platform", "darwin"), patch.object(config_sql.shutil, "which", return_value=None), \
            patch.object(os.path, "isfile", side_effect=lambda path: path == "/opt/homebrew/bin/unrar"), \
            patch.object(os, "access", return_value=True):
        assert config_sql.autodetect_unrar_binary() == "/opt/homebrew/bin/unrar"


def test_cbr_page_count_recovers_after_reader_becomes_available():
    from cps import usermanagement, web

    app = Flask(__name__)
    app.add_url_rule("/count/<int:book_id>", view_func=web.page_count)
    client = app.test_client()
    book = make_book(7, "", "sample")
    book.data[0].format = "CBR"
    with tempfile.TemporaryDirectory() as root, patch.object(fs.FileSystem, "_cache_dir", root):
        settings = SimpleNamespace(config_calibre_dir=root, config_content_thumbs_enabled=True,
                                   config_anonbrowse=1, config_rarfile_location=None)
        with patch.object(web, "config", settings), patch.object(usermanagement, "config", settings), \
                patch.object(web, "calibre_db", Mock()) as db:
            db.get_filtered_book.return_value = book
            path = content_page_count_path(fs.FileSystem(), 7)
            with patch.dict(sys.modules, {"rarfile": None}):
                assert client.get("/count/7").get_json() == {"count": 0}
                assert not os.path.exists(path)
            with open(path, "w", encoding="ascii") as old_cache:
                old_cache.write("0")
            reader = Mock()
            reader.RarFile.return_value.namelist.return_value = ["1.jpg", "2.jpg", "ComicInfo.xml"]
            with patch.dict(sys.modules, {"rarfile": reader}):
                assert client.get("/count/7").get_json() == {"count": 2}
                assert client.get("/count/7").get_json() == {"count": 2}
                reader.RarFile.assert_called_once()


def test_cbr_reader_filters_metadata_and_matches_browser_entries_by_name():
    from cps import usermanagement, web

    app = Flask(__name__)
    app.add_url_rule("/comic/<int:book_id>/<book_format>/<int:page>", view_func=web.get_comic_book)
    client = app.test_client()
    book = make_book(7, "", "sample")
    book.data[0].format = "CBR"
    settings = SimpleNamespace(config_calibre_dir="", config_anonbrowse=1, config_rarfile_location=None)
    reader = Mock()
    archive = reader.RarFile.return_value
    archive.namelist.return_value = ["000.xml", "1.jpg", "2.png", "notes.txt"]
    archive.read.side_effect = {"1.jpg": b"first", "2.png": b"second"}.__getitem__
    with patch.object(web, "config", settings), patch.object(usermanagement, "config", settings), \
            patch.object(web, "current_user", Mock()) as user, patch.object(web, "calibre_db", Mock()) as db, \
            patch.dict(sys.modules, {"rarfile": reader}):
        db.get_filtered_book.return_value = book
        user.role_viewer.return_value = False
        assert client.get("/comic/7/cbr/0").status_code == 403
        user.role_viewer.return_value = True
        first = client.get("/comic/7/cbr/0").get_json()
        assert first["name"] == "1.jpg" and first["last"] == 1 and first["page"] == 0
        assert first["content"] == "data:image/jpeg;base64,Zmlyc3Q="
        raw = client.get("/comic/7/cbr/0", headers={"X-Comic-Entry": "2.png"})
        assert raw.data == b"second" and raw.mimetype == "image/png"
        assert raw.cache_control.private and raw.cache_control.no_store
        assert client.get("/comic/7/cbr/2").status_code == 404
        assert client.get("/comic/7/cbr/0", headers={"X-Comic-Entry": "000.xml"}).status_code == 404
        assert archive.read.call_count == 2
        db.get_filtered_book.return_value = None
        assert client.get("/comic/7/cbr/0").status_code == 404


def test_original_page_requires_viewer_and_returns_exact_image_bytes():
    from cps import usermanagement, web

    app = Flask(__name__)
    app.add_url_rule("/page/<int:book_id>/<int:page>", view_func=web.page_original)
    client = app.test_client()
    with tempfile.TemporaryDirectory() as library:
        book = make_book(7, "", "sample")
        source = make_jpeg(1200, 1800)
        with zipfile.ZipFile(os.path.join(library, "sample.cbz"), "w") as archive:
            archive.writestr("000.xml", b"metadata")
            archive.writestr("001.JPG", source)
            archive.writestr("002.txt", b"not a page")
            archive.writestr("003.jpg", make_jpeg())
        settings = SimpleNamespace(config_calibre_dir=library, config_content_thumbs_enabled=True,
                                   config_anonbrowse=1)
        with patch.object(web, "config", settings), patch.object(usermanagement, "config", settings), \
                patch.object(web, "current_user", Mock()) as user, patch.object(web, "calibre_db", Mock()) as db:
            db.get_filtered_book.return_value = book
            user.role_viewer.return_value = False
            assert client.get("/page/7/1").status_code == 403
            user.role_viewer.return_value = True
            response = client.get("/page/7/1")
            assert response.status_code == 200
            assert response.mimetype == "image/jpeg"
            assert response.data == source
            assert response.cache_control.private
            assert client.get("/page/7/0").status_code == 404
            assert client.get("/page/7/3").status_code == 404
            db.get_filtered_book.return_value = None
            assert client.get("/page/7/1").status_code == 404
            db.get_filtered_book.return_value = book
            settings.config_content_thumbs_enabled = False
            assert client.get("/page/7/1").status_code == 404


def test_content_thumbnail_task_groups_archive_rows_without_lazy_book_relationships():
    rows = [
        (10, "Book A", "book-a", "CBZ"),
        (10, "Book A", "book-a-alt", "ZIP"),
        (11, "Book B", "book-b", "CBR"),
    ]

    books = TaskGenerateContentThumbnails._books_from_archive_rows(rows)

    assert [book.id for book in books] == [10, 11]
    assert books[0].path == "Book A"
    assert [(item.format, item.name) for item in books[0].data] == [
        ("CBZ", "book-a"),
        ("ZIP", "book-a-alt"),
    ]
    assert [(item.format, item.name) for item in books[1].data] == [("CBR", "book-b")]


def test_content_thumbnail_task_generates_and_skips_existing_jpeg_thumbnails():
    old_calibre_dir = getattr(config, "config_calibre_dir", None)
    had_calibre_dir = hasattr(config, "config_calibre_dir")
    old_cache_dir = fs.FileSystem._cache_dir

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            library_dir = os.path.join(tmpdir, "library")
            cache_dir = os.path.join(tmpdir, "cache")
            book_dir = os.path.join(library_dir, "Book")
            os.makedirs(book_dir)
            os.makedirs(cache_dir)

            archive_path = os.path.join(book_dir, "sample.cbz")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("001.jpg", make_jpeg())
                archive.writestr("002.jpg", make_jpeg())

            config.config_calibre_dir = library_dir
            fs.FileSystem._cache_dir = cache_dir

            task = TaskGenerateContentThumbnails()
            generated, skipped, failed = task.create_book_content_thumbnails(make_book(10, "Book", "sample"))

            assert (generated, skipped, failed) == (2, 0, 0)
            page1_key = content_thumb_key(10, 1, 160, "jpg")
            page2_key = content_thumb_key(10, 2, 160, "jpg")
            book_dir = content_book_dir(fs.FileSystem(), 10)
            assert os.path.isfile(os.path.join(book_dir, page1_key))
            assert os.path.isfile(os.path.join(book_dir, page2_key))
            with open(content_page_count_path(fs.FileSystem(), 10), "r", encoding="ascii") as count_file:
                assert count_file.read() == "2"

            generated, skipped, failed = task.create_book_content_thumbnails(make_book(10, "Book", "sample"))

            assert (generated, skipped, failed) == (0, 2, 0)
    finally:
        if had_calibre_dir:
            config.config_calibre_dir = old_calibre_dir
        else:
            delattr(config, "config_calibre_dir")
        fs.FileSystem._cache_dir = old_cache_dir


def test_content_thumbnail_task_generates_only_display_webp_for_avif_entries():
    old_calibre_dir = getattr(config, "config_calibre_dir", None)
    had_calibre_dir = hasattr(config, "config_calibre_dir")
    old_cache_dir = fs.FileSystem._cache_dir

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            library_dir = os.path.join(tmpdir, "library")
            cache_dir = os.path.join(tmpdir, "cache")
            book_dir = os.path.join(library_dir, "Book")
            os.makedirs(book_dir)
            os.makedirs(cache_dir)

            archive_path = os.path.join(book_dir, "sample.cbz")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("001.avif", b"fake-avif")

            config.config_calibre_dir = library_dir
            fs.FileSystem._cache_dir = cache_dir

            task = TaskGenerateContentThumbnails()

            def fake_avif_writer(raw, target_path):
                with open(target_path, "wb") as target:
                    target.write(b"webp")
                return True

            task._write_avif_thumbnail = fake_avif_writer
            generated, skipped, failed = task.create_book_content_thumbnails(make_book(11, "Book", "sample"))

            assert (generated, skipped, failed) == (1, 0, 0)
            thumb_key = content_thumb_key(11, 1, 160, "avif")
            assert os.path.isfile(os.path.join(content_book_dir(fs.FileSystem(), 11), thumb_key))
            assert not os.path.exists(os.path.join(cache_dir, "content_thumbs", "co", "content_b11_p1.avif"))
    finally:
        if had_calibre_dir:
            config.config_calibre_dir = old_calibre_dir
        else:
            delattr(config, "config_calibre_dir")
        fs.FileSystem._cache_dir = old_cache_dir


def test_content_thumbnail_task_skips_existing_legacy_content_cache():
    old_calibre_dir = getattr(config, "config_calibre_dir", None)
    had_calibre_dir = hasattr(config, "config_calibre_dir")
    old_cache_dir = fs.FileSystem._cache_dir

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            library_dir = os.path.join(tmpdir, "library")
            cache_dir = os.path.join(tmpdir, "cache")
            book_dir = os.path.join(library_dir, "Book")
            os.makedirs(book_dir)
            os.makedirs(cache_dir)

            archive_path = os.path.join(book_dir, "sample.cbz")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("001.jpg", make_jpeg())

            config.config_calibre_dir = library_dir
            fs.FileSystem._cache_dir = cache_dir

            cache = fs.FileSystem()
            legacy_key = legacy_content_thumb_key(12, 1, 160, "jpg")
            legacy_path = cache.get_cache_file_path(legacy_key, "content_thumbs")
            with open(legacy_path, "wb") as legacy:
                legacy.write(b"legacy")

            task = TaskGenerateContentThumbnails()
            generated, skipped, failed = task.create_book_content_thumbnails(make_book(12, "Book", "sample"))

            assert (generated, skipped, failed) == (0, 1, 0)
    finally:
        if had_calibre_dir:
            config.config_calibre_dir = old_calibre_dir
        else:
            delattr(config, "config_calibre_dir")
        fs.FileSystem._cache_dir = old_cache_dir


def test_partial_lexical_cache_cannot_override_natural_page_order():
    from cps import content_thumbs, usermanagement, web

    try:
        from natsort import natsorted
    except ImportError:
        def natsorted(names):
            return sorted(names, key=lambda name: int(name.split('.')[0]))

    app = Flask(__name__)
    app.add_url_rule("/thumb/<int:book_id>/<int:page>", view_func=web.page_thumb)
    app.add_url_rule("/original/<int:book_id>/<int:page>", view_func=web.page_original)
    client = app.test_client()
    with tempfile.TemporaryDirectory() as library:
        second = make_jpeg(100, 200)
        tenth = make_jpeg(200, 100)
        with zipfile.ZipFile(os.path.join(library, "sample.cbz"), "w") as archive:
            archive.writestr("1.jpg", make_jpeg())
            archive.writestr("10.jpg", tenth)
            archive.writestr("2.jpg", second)

        book = make_book(17, "", "sample")
        settings = SimpleNamespace(config_content_thumbs_enabled=True, config_anonbrowse=1,
                                   config_calibre_dir=library)
        with patch.object(content_thumbs, "sort", natsorted), patch.object(content_thumbs, "PAGE_ORDER_VERSION", "v2n"), \
                patch.object(config, "config_calibre_dir", library, create=True), \
                patch.object(fs.FileSystem, "_cache_dir", library), patch.object(web, "config", settings), \
                patch.object(usermanagement, "config", settings), patch.object(web, "current_user", Mock()), \
                patch.object(web, "calibre_db", Mock()) as db:
            db.get_filtered_book.return_value = book
            cache = fs.FileSystem()
            directory = content_book_dir(cache, book.id)
            old = os.path.join(directory, "p000002_w160.jpg")
            legacy = cache.get_cache_file_path(legacy_content_thumb_key(book.id, 2, 512, "jpg"), "content_thumbs")
            for path in (old, legacy, os.path.join(directory, "p000002.jpg")):
                with open(path, "wb") as output:
                    output.write(tenth)

            task = TaskGenerateContentThumbnails()
            assert task.create_book_content_thumbnails(book) == (3, 0, 0)
            assert task.create_book_content_thumbnails(book) == (0, 3, 0)
            assert client.get("/original/17/2").data == second
            for width in (160, 512, 512):
                with client.get("/thumb/17/2?w={}".format(width)) as response:
                    assert response.status_code == 200
                    assert Image.open(BytesIO(response.data)).size == (width, width * 2)
            with open(old, "rb") as previous:
                assert previous.read() == tenth


def test_legacy_content_key_parser_accepts_plain_and_prefixed_legacy_names():
    assert parse_legacy_content_key("content_b942_p207_w160.jpg") == (942, 207, 160, "jpg")
    assert parse_legacy_content_key("7a_content_b942_p207_w160.jpg") == (942, 207, 160, "jpg")
    assert parse_legacy_content_key("content_b3959_p1.avif") == (3959, 1, None, "avif")
    assert parse_legacy_content_key("p000207_w160.jpg") is None


def test_migrate_content_thumbnail_cache_moves_legacy_files_to_book_folders():
    old_cache_dir = fs.FileSystem._cache_dir

    try:
        with tempfile.TemporaryDirectory() as cache_dir:
            fs.FileSystem._cache_dir = cache_dir
            cache = fs.FileSystem()
            legacy_key = legacy_content_thumb_key(942, 207, 160, "jpg")
            legacy_path = cache.get_cache_file_path(legacy_key, "content_thumbs")
            with open(legacy_path, "wb") as legacy:
                legacy.write(b"legacy")

            task = TaskMigrateContentThumbnailCache()
            task.run(None)

            migrated_path = os.path.join(content_book_dir(cache, 942), "p000207_w160.jpg")
            assert os.path.isfile(migrated_path)
            assert not os.path.exists(legacy_path)
            assert task.migrated == 1
            assert task.failed == 0
    finally:
        fs.FileSystem._cache_dir = old_cache_dir


if __name__ == "__main__":
    test_parallel_thumbnail_requests_can_create_the_same_directories()
    test_unrar_tool_prefers_valid_override_and_recovers_after_migration()
    test_unrar_autodetection_on_mac_without_homebrew_on_path()
    test_cbr_page_count_recovers_after_reader_becomes_available()
    test_cbr_reader_filters_metadata_and_matches_browser_entries_by_name()
    test_original_page_requires_viewer_and_returns_exact_image_bytes()
    test_partial_lexical_cache_cannot_override_natural_page_order()
    test_content_thumbnail_task_groups_archive_rows_without_lazy_book_relationships()
    test_content_thumbnail_task_generates_and_skips_existing_jpeg_thumbnails()
    test_content_thumbnail_task_generates_only_display_webp_for_avif_entries()
    test_content_thumbnail_task_skips_existing_legacy_content_cache()
    test_legacy_content_key_parser_accepts_plain_and_prefixed_legacy_names()
    test_migrate_content_thumbnail_cache_moves_legacy_files_to_book_folders()
