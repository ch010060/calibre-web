"""Synthetic offline proposals, gallery, and scoped review writes."""
import unittest
from unittest.mock import patch

if __package__:
    from . import test_advanced_preferences as fixture
else:
    import test_advanced_preferences as fixture

from cps import ai_tags, db, smart_filters, ub, web


class GalleryReviewTest(unittest.TestCase):
    def setUp(self):
        base = fixture.AdvancedTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.sql, self.user, self.client = base.sql, base.user, base.client
        self.user.role_admin = lambda: False
        self.user.role_edit = lambda: True
        library = smart_filters.calibre_db
        for mock in (patch.object(ai_tags, "calibre_db", library),
                     patch.multiple(web, current_user=self.user, calibre_db=library,
                                    _first_reader_format=lambda book: "cbz",
                                    check_read_formats=lambda book: ["cbz"])):
            mock.start()
            self.addCleanup(mock.stop)
        app = self.client.application
        app.add_url_rule("/test/<int:book_id>", "web.gallery_ai_tags",
                         web.gallery_ai_tags.__wrapped__, methods=["POST"])
        ctx = app.test_request_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        self.book = library.get_filtered_book(3)

    def stage(self, code=1, name="Blue", accepted=False, uuid="3"):
        with self.sql.get_bind().begin() as connection:
            return ai_tags.stage(self.sql, connection, 3, uuid, code, name, accepted=accepted)

    def rows(self):
        return ai_tags.gallery(self.book)["tags"]

    def post(self, tag, action="accept", status=200, path="/test/3?account=7"):
        response = self.client.post(path, json=dict(id=tag["id"], version=tag["version"], action=action))
        self.assertEqual(response.status_code, status)
        if status in (409, 200):
            self.assertIn("no-store", response.headers["Cache-Control"])
            return response.get_json()["tags"]

    def test_batch_order_and_promotions(self):
        for code in (10, 11, 12):
            self.sql.execute(db.Tags.__table__.insert(), dict(id=code, name=str(code)))
        self.sql.commit()
        for code in (12, 11, 10):
            self.assertTrue(self.stage(code, str(code), accepted=code == 10))
        tags = self.rows()
        self.assertEqual([t["id"] for t in tags], ["10", "12", "11"])
        self.assertEqual([t["ai"] for t in self.post(tags[2])], ["accepted", "accepted", "pending"])

    def test_atomic_promote_replay_and_undo(self):
        self.assertTrue(self.stage())
        self.assertFalse(self.stage(accepted=True))
        pending, = self.rows()
        self.assertEqual(pending["ai"], "pending")
        self.assertEqual(self.sql.execute(ai_tags.accepted_links()).all(), [])
        accepted, = self.post(pending)
        self.assertEqual(accepted["ai"], "accepted")
        self.assertEqual(self.sql.execute(ai_tags.accepted_links()).all(), [(3, 1)])
        self.assertFalse(self.stage())
        self.assertEqual(self.post(pending, status=409), [accepted])
        self.user.id = 8
        self.post(accepted, "undo", 409, "/test/3?account=8")
        self.user.id = 7
        again, = self.post(accepted, "undo")
        self.assertEqual(again["ai"], "pending")
        self.assertNotEqual(again["version"], pending["version"])
        self.post(pending, status=409)
        self.assertEqual(self.book.tags, [])

    def test_manual_wins_even_after_recognition_but_not_across_namespaces(self):
        self.assertTrue(self.stage(accepted=True))
        self.assertTrue(self.stage(4, "角色:Blue"))
        self.sql.execute(db.books_tags_link.insert(), dict(book=3, tag=1))
        self.sql.commit()
        self.assertFalse(self.stage())
        self.assertEqual(self.sql.execute(ai_tags.accepted_links()).all(), [])
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual([(t["group"], t["ai"]) for t in rows if "ai" in t], [("角色", "pending")])
        self.assertEqual([t["id"] for t in rows if "ai" not in t], ["1"])

    def test_stale_names_denied_tags_and_reused_ids(self):
        self.assertFalse(self.stage(uuid="previous"))
        self.assertFalse(self.stage(name="Old name"))
        self.assertTrue(self.stage(2, "Hidden", True))
        self.assertTrue(self.stage())
        tag, = self.rows()
        self.sql.execute(db.Tags.__table__.update().where(db.Tags.id == 1).values(name="New name"))
        self.sql.commit()
        self.assertEqual(self.rows(), [])
        self.post(tag, status=409)
        self.assertEqual(self.sql.execute(ai_tags.accepted_links()).all(), [])
        self.assertTrue(self.stage(name="New name"))
        renamed, = self.rows()
        self.assertNotEqual(tag["version"], renamed["version"])
        self.post(tag, status=409)
        self.post(renamed)
        self.sql.execute(db.Tags.__table__.update().where(db.Tags.id == 1).values(name="Another name"))
        self.sql.execute(db.Tags.__table__.insert(), dict(id=8, name="New name"))
        self.sql.commit()
        self.assertTrue(self.stage(8, "New name"))
        replacement, = self.rows()
        self.assertEqual((replacement["id"], replacement["ai"]), ("8", "pending"))
        self.assertFalse(self.stage(8, "New name", accepted=True))

    def test_width_variants_cannot_create_a_second_ai_or_shadow_a_manual_tag(self):
        self.sql.execute(db.Tags.__table__.insert(), dict(id=8, name="Ｂｌｕｅ"))
        self.sql.commit()
        self.assertTrue(self.stage(accepted=True))
        self.assertFalse(self.stage(8, "Ｂｌｕｅ"))
        self.sql.execute(db.books_tags_link.insert(), dict(book=3, tag=8))
        self.sql.commit()
        self.assertEqual(self.sql.execute(ai_tags.accepted_links()).all(), [])
        tag, = self.rows()
        self.assertNotIn("ai", tag)
        self.assertEqual(tag["id"], "8")

    def test_viewers_cannot_vote_and_no_forged_tags(self):
        self.stage()
        tag, = self.rows()
        self.post(tag, "insert", 400)
        self.post(tag, status=403, path="/test/3?account=8")
        self.post(tag, status=404, path="/test/5?account=7")
        self.user.role_edit = lambda: False
        self.assertEqual(self.rows(), [])
        self.post(tag, status=403)
        self.user.role_admin = lambda: True
        accepted, = self.post(tag)
        self.user.role_admin = lambda: False
        self.assertEqual(self.rows(), [accepted])
