"""Gallery routes use the same private membership as the reader."""
from io import BytesIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image
from sqlalchemy import text

if __package__:
    from . import test_page_favorites as fixtures
else:
    import test_page_favorites as fixtures
from cps import db, page_favorites, page_gallery, personal_shelves, ub, web


class PageGalleryTest(TestCase):
    def setUp(self):
        fixture = fixtures.PageFavoritesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.client = fixture.client
        image = BytesIO()
        Image.new("RGB", (320, 180), "blue").save(image, "PNG")
        self.raw = image.getvalue()
        fixture.pack({"01.png": self.raw, "02.png": self.raw})
        self.session = fixture.session
        self.session.execute(text("ATTACH ':memory:' AS calibre"))
        db.Base.metadata.create_all(self.session.connection())
        self.session.execute(db.Books.__table__.insert(), dict(
            id=1, uuid=fixture.book.uuid, title="Synthetic", path="", author_sort="A", sort="A", series_index=1))
        self.session.execute(db.Data.__table__.insert(), dict(
            book=1, format="CBZ", name="demo", uncompressed_size=1))
        self.session.commit()
        library = SimpleNamespace(session=self.session, common_filters=lambda: db.Books.id == 1,
                                  get_filtered_book=page_favorites.calibre_db.get_filtered_book)
        for module in (page_gallery, personal_shelves):
            mock = patch.object(module, "calibre_db", library)
            mock.start()
            self.addCleanup(mock.stop)
        web.config.config_content_thumbs_enabled = True
        app = self.client.application
        app.secret_key = "synthetic-test"
        app.add_url_rule("/gallery", "web.favorite_gallery", web.favorite_gallery)
        app.add_url_rule("/thumb/<int:favorite_id>", "web.favorite_thumb", web.favorite_thumb)
        app.add_url_rule("/original/<int:favorite_id>", "web.favorite_original", web.favorite_original)
        app.add_url_rule("/remove", "web.remove_favorite_page", web.remove_favorite_page, methods=["POST"])
        app.add_url_rule("/undo", "web.undo_favorite_page", web.undo_favorite_page, methods=["POST"])
        app.add_url_rule("/cover/<int:book_id>", "web.get_cover", web.get_cover)
        app.add_url_rule("/book/<int:book_id>", "web.show_book", web.show_book)
        app.add_url_rule("/read/<int:book_id>/<book_format>", "web.read_book", web.read_book)
        self.fixture.change((1, None), (2, None))

    def gallery(self, uid=1):
        def render(template, **kwargs):
            return dict(kwargs["payload"], count=page_gallery.visible_counts())
        with patch.object(web, "_", str), patch.object(web, "render_title_template", render):
            return self.client.get("/gallery", headers={"X-Account": str(uid)})

    def test_scope_order_and_metadata(self):
        result = self.gallery()
        self.assertEqual(result.status_code, 200)
        self.assertIn("no-store", result.cache_control.to_header())
        self.assertEqual([item["page"] for item in result.json["items"]], [2, 1])
        self.assertEqual(result.json["count"], 2)
        self.assertNotIn("name", result.json["items"][0])
        self.assertTrue(result.json["items"][0]["wide"])
        self.assertEqual(self.gallery(2).json["items"], [])
        self.assertEqual(self.gallery(3).status_code, 403)
        self.assertEqual(self.gallery(0).status_code, 403)
        with patch.object(page_gallery.calibre_db, "common_filters", lambda: db.Books.id == 2):
            self.assertEqual(self.gallery().json["count"], 0)
        self.session.query(db.Books).update(dict(uuid="different"))
        result = self.gallery().json
        self.assertEqual(result["items"], [])
        self.assertEqual(result["count"], 0)

    def test_resume_uses_only_current_account_and_visible_format(self):
        def bookmark(key="1", user=1, fmt="CBZ"):
            return ub.Bookmark(user_id=user, book_id=1, format=fmt, bookmark_key=key)

        self.session.add_all([bookmark("0"), bookmark("1", user=2), bookmark("1", fmt="CBR"),
                              bookmark("string"), bookmark("-3")])
        self.session.commit()
        self.assertEqual(self.gallery().json["resume"], {})
        self.session.add(bookmark())
        self.session.commit()
        with patch.object(web, "_open_comic_archive", side_effect=AssertionError):
            data = self.gallery().json
        self.assertEqual(data["resume"], {"1:cbz": {"page": 2, "url": "/read/1/cbz?source=favorites"}})
        self.assertEqual(data["items"][0]["format"], "cbz")
        self.assertIn("favorite=", data["items"][0]["reader"])
        self.assertEqual(self.gallery(2).json["resume"], {})
        self.fixture.pack({"02.png": b"replacement"})
        self.assertEqual(self.gallery().json["resume"], {})

    def test_private_thumbnail_and_unresolved_page(self):
        thumb = self.gallery().json["items"][0]["thumb"]
        response = self.client.get(thumb)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(Image.open(BytesIO(response.data)).size, (160, 90))
        self.assertEqual(self.client.get(thumb, headers={"X-Account": "2"}).status_code, 404)
        self.fixture.pack({"02.png": b"replacement"})
        item = self.gallery().json["items"][0]
        self.assertTrue(item["unresolved"])
        self.assertIsNone(item["reader"])
        self.assertEqual(self.client.get(thumb).status_code, 404)
        self.assertEqual(self.client.post("/remove", json=dict(id=item["id"])).status_code, 200)
        for model in (ub.Bookmark, ub.PersonalShelf, ub.ComicHistory, ub.ReadBook):
            self.assertEqual(self.session.query(model).count(), 0)

    def test_book_undo_keeps_original_order(self):
        first = self.session.query(ub.PageFavorite).filter_by(id=1).one().created_at
        deleted = self.fixture.change((1, None), active=False).json
        restore = dict(revision=deleted["revision"], undo=deleted["undo"])
        self.assertEqual(self.client.post("/1/cbz", json=restore).status_code, 200)
        self.assertEqual(self.session.query(ub.PageFavorite).filter_by(page=1).one().created_at, first)
        self.assertEqual([i["page"] for i in self.gallery().json["items"]], [2, 1])
        deleted = self.fixture.change((1, None), (2, None), active=False).json
        self.assertFalse(self.gallery().json["items"])
        restored = self.client.post("/1/cbz", json=dict(revision=deleted["revision"], undo=deleted["undo"]))
        self.assertEqual(len(restored.json["items"]), 2)

    def test_thumbnail_source_and_reuse(self):
        thumb = self.gallery().json["items"][0]["thumb"]
        with patch.object(web, "_send_cached_content_thumbnail_if_available", side_effect=AssertionError):
            self.assertEqual(self.client.get(thumb).status_code, 200)
        with patch.object(web, "_open_comic_archive", side_effect=AssertionError):
            self.assertEqual(self.client.get(thumb).status_code, 200)

    def test_original_is_byte_exact_and_does_not_start_a_read(self):
        link = self.gallery().json["items"][0]
        self.assertIn("source=favorites", link["reader"])
        url = link["original"]
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.raw)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(self.client.get(url, headers={"X-Account": "2"}).status_code, 404)
        self.assertEqual(self.client.get(url, headers={"X-Account": "3"}).status_code, 403)
        self.fixture.pack({"02.png": b"replacement"})
        self.assertEqual(self.client.get(url).status_code, 404)
        for model in (ub.Bookmark, ub.PersonalShelf, ub.ComicHistory, ub.ReadBook, ub.Downloads):
            self.assertEqual(self.session.query(model).count(), 0)

    def test_undo_is_short_lived_and_account_bound(self):
        other = {"X-Account": "2"}
        self.assertEqual(self.client.post("/remove", json=dict(id=True)).status_code, 400)
        self.assertEqual(self.client.post("/remove", json=dict(id=1), headers=other).status_code, 404)
        payload = self.client.post("/remove", json=dict(id=1)).json
        self.assertEqual(self.gallery().json["count"], 1)
        self.assertEqual(self.client.post("/undo", json=payload, headers=other).status_code, 403)
        self.assertEqual(self.client.post("/undo", json=dict(undo="invalid")).status_code, 400)
        with patch("itsdangerous.timed.TimestampSigner.get_timestamp", return_value=2**34):
            self.assertEqual(self.client.post("/undo", json=payload).status_code, 400)
        self.assertGreater(self.client.post("/undo", json=payload).json["id"], 2)
        self.assertEqual(self.client.post("/undo", json=payload).status_code, 409)
        self.assertEqual([item["page"] for item in self.gallery().json["items"]], [2, 1])
