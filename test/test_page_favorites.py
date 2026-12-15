"""Synthetic archives and an isolated settings database for page favorites."""
import os
import tarfile
import zipfile
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import constants, page_favorites, ub, web


class PageFavoritesTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "demo.cbz"
        self.pack({"01.jpg": b"first", "02.jpg": b"second", "info.txt": b"notes"})
        self.book = SimpleNamespace(id=1, uuid="synthetic", path="", data=[
            SimpleNamespace(format=fmt, name="demo") for fmt in ("CBZ", "CBT")])
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        ub.Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        library = SimpleNamespace(get_filtered_book=lambda key: self.book if key == 1 else None)
        for module, attr, value in ((web, "config", SimpleNamespace(config_calibre_dir=temp.name)),
                                    (page_favorites, "calibre_db", library), (ub, "session", self.session)):
            mock = patch.object(module, attr, value)
            mock.start()
            self.addCleanup(mock.stop)
        app = Flask(__name__)
        app.secret_key = os.urandom(32)
        app.testing = True
        login = LoginManager(app)

        @login.request_loader
        def account(req):
            uid = int(req.headers.get("X-Account", "1"))
            return SimpleNamespace(id=uid, is_authenticated=True, is_anonymous=uid == 0,
                                   role_viewer=lambda: uid != 3)

        app.add_url_rule("/<int:book_id>/<book_format>", "web.page_favorites_api",
                         web.page_favorites_api, methods=["GET", "POST"])
        self.client = app.test_client()

    def pack(self, members):
        with zipfile.ZipFile(self.path, "w") as archive:
            for name, raw in members.items():
                archive.writestr(name, raw)

    def snapshot(self, uid=1, fmt="cbz"):
        response = self.client.get(f"/1/{fmt}", headers={"X-Account": str(uid)})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        return response.json

    def change(self, *pages, uid=1, active=True, revision=None, fmt="cbz"):
        if revision is None:
            revision = self.snapshot(uid, fmt)["revision"]
        return self.client.post(f"/1/{fmt}", headers={"X-Account": str(uid)}, json={
            "revision": revision, "active": active, "pages": [dict(page=p, name=n) for p, n in pages]})

    def test_exact_reader_name_precedes_index_and_fallback_uses_server_order(self):
        state = self.change((1, "02.jpg")).json
        self.assertEqual(state["items"], [dict(id=1, name="02.jpg", page=2, wide=False)])
        before = self.session.query(ub.PageFavorite).one().created_at
        self.assertEqual(self.change((2, None)).json, state)
        self.assertEqual(self.session.query(ub.PageFavorite).one().created_at, before)
        state = self.change((1, None), (2, "02.jpg")).json
        self.assertEqual(len(state["items"]), 2)
        with patch.object(web, "_open_comic_archive", side_effect=AssertionError) as opened:
            self.assertEqual(self.snapshot(), state)
            opened.assert_not_called()
        self.assertFalse(self.change((1, None), (2, None), active=False).json["items"])
        self.assertGreater(self.change((1, None)).json["items"][0]["id"], 2)
        for model in (ub.ComicHistory, ub.Bookmark, ub.PersonalShelf, ub.ReadBook):
            self.assertEqual(self.session.query(model).count(), 0)

    def test_scope_restrictions_and_account_cleanup(self):
        from cps import admin
        self.change((1, None))
        self.assertEqual(self.snapshot(uid=2)["items"], [])
        self.assertEqual(self.change((1, None), uid=2, revision=self.snapshot()["revision"]).status_code, 409)
        self.change((2, None), uid=2)
        for uid in (0, 3):
            headers = {"X-Account": str(uid)}
            self.assertEqual(self.client.get("/1/cbz", headers=headers).status_code, 403)
            self.assertEqual(self.client.post("/1/cbz", headers=headers, json={}).status_code, 403)
        for url in ("/2/cbz", "/1/cbr", "/1/pdf", "/1/zip"):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.book.uuid = "different"
        self.assertFalse(self.snapshot()["items"])
        self.book.uuid = "synthetic"
        self.session.add(ub.User(id=2, name="two", email="two@example.invalid", role=constants.ROLE_ADMIN))
        self.session.commit()
        with patch.object(admin, "_", lambda msg, **kw: msg % kw):
            admin._delete_user(SimpleNamespace(id=1, name="one"))
        self.assertFalse(self.snapshot()["items"])
        self.assertEqual(self.snapshot(uid=2)["items"][0]["page"], 2)

    def test_repack_relocates_only_unchanged_images_and_checks_both_pages(self):
        before = self.change((1, None), (2, None)).json
        self.pack({"00.jpg": b"intro", "01.jpg": b"first", "02.jpg": b"replaced"})
        self.assertEqual(self.change((1, None), revision=before["revision"]).status_code, 409)
        after = self.snapshot()
        self.assertEqual(after["items"], [dict(id=1, name="01.jpg", page=2, wide=False)])
        self.assertEqual(after["unresolved"], [dict(id=2, page=2)])
        new = self.change((3, "02.jpg")).json
        self.assertEqual(new["unresolved"], [])
        self.assertEqual(new["items"][1], dict(id=3, name="02.jpg", page=3, wide=False))
        self.pack({"00.jpg": b"intro"})
        self.assertFalse(self.snapshot()["items"])

    def test_same_size_and_preserved_mtime_still_invalidates_replaced_file(self):
        self.change((1, None))
        original = self.path.stat()
        self.path = self.path.with_name("replacement.cbz")
        self.pack({"01.jpg": b"other", "02.jpg": b"second", "info.txt": b"notes"})
        self.assertEqual(self.path.stat().st_size, original.st_size)
        os.utime(self.path, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.path.replace(self.path.with_name("demo.cbz"))
        self.assertTrue(self.snapshot()["unresolved"])

    def test_invalid_and_ambiguous_changes_are_atomic(self):
        for pages in [[], [(True, None)], [(0, "01.jpg")], [(1, [])], [(1, "01.jpg"), (1, None)],
                      [(1, None), (2, None), (3, None)]]:
            self.assertEqual(self.change(*pages).status_code, 400)
        self.assertEqual(self.change((1, None), active=1).status_code, 400)
        self.assertEqual(self.change((1, None), (2, "missing.jpg")).status_code, 409)
        self.assertFalse(self.snapshot()["items"])
        with self.assertWarns(UserWarning), zipfile.ZipFile(self.path, "a") as archive:
            archive.writestr("02.jpg", b"duplicate")
        self.assertEqual(self.change((1, None), (2, None)).status_code, 409)
        self.assertFalse(self.snapshot()["items"])

    def test_change_during_save_rolls_back_both_pages(self):
        version = self.snapshot()["revision"]
        with patch.object(page_favorites, "revision", side_effect=[version, "changed"]):
            self.assertEqual(self.change((1, None), (2, None), revision=version).status_code, 409)
        self.assertFalse(self.snapshot()["items"])

    def test_tar_and_wide_image_metadata(self):
        buf = BytesIO()
        Image.new("RGB", (24, 8)).save(buf, "PNG")
        with tarfile.open(self.path.with_suffix(".cbt"), "w") as archive:
            info = tarfile.TarInfo("wide.png")
            info.size = buf.tell()
            buf.seek(0)
            archive.addfile(info, buf)
        self.assertEqual(self.change((1, None), fmt="cbt").status_code, 200)
        self.assertTrue(self.session.query(ub.PageFavorite).one().wide)
        self.assertFalse(self.snapshot()["items"])
        avif = b"\x00\x00\x00\x10ftypavif\x00\x00\x00\x00"
        size = b"\x00\x00\x00\x14ispe" + bytes(4) + (80).to_bytes(4, "big") + (40).to_bytes(4, "big")
        self.assertTrue(page_favorites._wide(avif + size))
        self.assertFalse(page_favorites._wide(avif + size + size))
