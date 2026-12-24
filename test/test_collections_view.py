"""Isolated collection views, queue revisions and signed, account-local undo."""
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, inspect, text

if __package__:
    from . import test_personal_shelves as fixture
else:
    import test_personal_shelves as fixture

import cps
from cps import collections_view as view, db, home_history, page_gallery, personal_shelves, ub, web


class CollectionMigrationTest(unittest.TestCase):
    def test_existing_members_survive_partial_and_repeated_upgrade(self):
        for previous in ("", ", later_rank INTEGER", ", later_pinned BOOLEAN"):
            with self.subTest(previous=previous):
                engine = create_engine("sqlite://")
                self.addCleanup(engine.dispose)
                with engine.begin() as conn:
                    conn.execute(text("CREATE TABLE personal_shelf (user_id INTEGER, book_id INTEGER, "
                                      "favorite_at DATETIME, later_at DATETIME" + previous + ")"))
                    conn.execute(text("INSERT INTO personal_shelf (user_id, book_id, later_at) "
                                      "VALUES (1, 2, '2026-01-01')"))
                ub.migrate_personal_order(engine)
                with engine.begin() as conn:
                    self.assertEqual(tuple(conn.execute(text(
                        "SELECT book_id, later_at, later_rank, later_pinned FROM personal_shelf")).fetchone()),
                        (2, "2026-01-01", None, None))
                    conn.execute(text("UPDATE personal_shelf SET later_rank=9, later_pinned=1"))
                ub.migrate_personal_order(engine)
                self.assertEqual(len(inspect(engine).get_columns("personal_shelf")), 6)
                with engine.connect() as conn:
                    self.assertEqual(tuple(conn.execute(text(
                        "SELECT later_rank, later_pinned FROM personal_shelf")).fetchone()), (9, 1))


class CollectionsViewTest(unittest.TestCase):
    def setUp(self):
        base = fixture.PersonalShelvesTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.client, self.sql = base.client, base.session
        self.config = base.library.config
        self.config.config_books_per_page = 60
        self.counts = {1: 100, 2: 20, 3: 40, 4: 99, 6: 110}
        for p in (patch.object(cps, "calibre_db", base.library), patch.multiple(
                view, calibre_db=base.library, config=self.config, _page_counts=lambda ids: self.counts,
                _=lambda s: s)):
            p.start()
            self.addCleanup(p.stop)
        app = self.client.application
        app.secret_key = "synthetic"
        app.add_url_rule("/shelves", "web.shelf_center", web.shelf_center)
        app.add_url_rule("/queue", "web.collection_queue", web.collection_queue, methods=["POST"])
        app.add_url_rule("/read/<int:book_id>/<book_format>", "web.read_book")
        app.add_url_rule("/book/<int:book_id>", "web.show_book")
        app.add_url_rule("/cover/<int:book_id>", "web.get_cover")
        app.add_url_rule("/pages", "web.favorite_gallery")
        app.add_url_rule("/thumb/<int:favorite_id>", "web.favorite_thumb")
        self.date = datetime(2025, 2, 1)
        for key in range(1, 7):
            self.sql.add(ub.PersonalShelf(user_id=1, book_id=key, later_at=self.date + timedelta(days=key),
                                          favorite_at=self.date if key in (1, 2) else None))
        self.sql.add(ub.PersonalShelf(user_id=2, book_id=1, later_at=self.date))
        self.sql.commit()

    def browse(self, tab="later", uid=1, **params):
        with patch.object(view, "render_title_template", return_value="OK") as render:
            response = self.client.get("/shelves", query_string=dict(tab=tab, **params),
                                       headers={"X-Account": str(uid)})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            return render.call_args.kwargs

    def post(self, action, ids=None, *, uid=1, kind="later", version=None, **changes):
        changes.setdefault("account", uid)
        if version is None:
            version = self.browse(uid=uid)["version"]
        return self.client.post("/queue", headers={"X-Account": str(uid)}, json=dict(
            action=action, kind=kind, ids=ids, version=version, **changes))

    def row(self, key):
        return self.sql.query(ub.PersonalShelf).filter_by(user_id=1, book_id=key).one()

    def order(self):
        return personal_shelves.ids(1)["later"]

    def test_account_access_and_atomic_validation(self):
        self.assertEqual(self.browse(uid=2)["sequence"], [1])
        self.assertEqual(self.post("pin", [1], account=2).status_code, 403)
        self.assertEqual(self.post("remove", [1], uid=0, version="").status_code, 403)
        self.assertEqual(self.post("remove", [6, 1], uid=2).status_code, 409)
        self.assertEqual(personal_shelves.ids(2)["later"], [1])
        self.sql.add(ub.ArchivedBook(user_id=1, book_id=2, is_archived=True))
        self.sql.commit()
        self.assertEqual(self.browse()["sequence"], [6, 4, 3, 1])
        self.assertEqual(self.post("pin", [2]).status_code, 404)
        self.assertEqual(self.post("move", [6], target=2).status_code, 404)
        self.assertEqual(self.post("remove", [1, 999]).status_code, 404)
        for bad in ([True], [1, 1], [2**63], [], list(range(1, 102)), "1"):
            self.assertEqual(self.post("remove", bad).status_code, 400)
        self.assertEqual(self.post("move", [1], target=True).status_code, 400)
        self.assertEqual(self.post("pin", [1], kind="favorite").status_code, 400)
        self.assertEqual(self.order(), [6, 5, 4, 3, 2, 1])

    def test_pin_move_and_stale_device(self):
        initial = self.browse()["version"]
        first = self.post("pin", [1], version=initial)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json["version"], self.browse()["version"])
        self.assertEqual(self.order(), [1, 6, 5, 4, 3, 2])
        self.assertEqual(self.post("move", [6], target=2, version=initial).status_code, 409)
        self.assertEqual(self.post("move", [6], target=1).status_code, 400)
        self.assertEqual(self.post("move", [6], target=3).status_code, 200)
        self.assertEqual(self.order(), [1, 5, 4, 3, 6, 2])
        self.assertEqual(self.post("pin", [2]).status_code, 200)
        self.assertEqual(self.browse(order="recent")["sequence"], [2, 1, 6, 4, 3])
        self.assertEqual(self.post("move", [1], target=2).status_code, 200)
        self.assertEqual(self.order(), [1, 2, 5, 4, 3, 6])
        self.assertEqual(self.post("pin", [1]).status_code, 200)
        self.assertEqual(self.order(), [2, 1, 5, 4, 3, 6])
        self.assertEqual(personal_shelves.ids(2)["later"], [1])

    def test_signed_undo_restores_order_and_separate_flags(self):
        self.post("pin", [1])
        before = self.browse()["version"]
        original = self.order()
        result = self.post("remove", [1, 6])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.order(), [5, 4, 3, 2])
        self.assertEqual(personal_shelves.ids(1)["favorite"], [2, 1])
        token = result.json["undo"]
        self.assertEqual(self.post("restore", token=token+"x").status_code, 400)
        self.assertEqual(self.post("restore", token=token, uid=2).status_code, 403)
        self.assertEqual(self.post("restore", token=token, kind="favorite").status_code, 403)
        with patch("itsdangerous.timed.time.time", return_value=time.time() + 121):
            self.assertEqual(self.post("restore", token=token).status_code, 400)
        restored = self.post("restore", token=token, version=result.json["version"])
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.json["version"], before)
        self.assertEqual(self.order(), original)
        self.assertEqual(self.post("restore", token=token).status_code, 409)
        self.assertTrue(self.row(1).later_pinned)
        favorite = self.post("remove", [1], kind="favorite")
        self.assertIsNone(self.row(1).favorite_at)
        self.assertTrue(self.row(1).later_pinned)
        self.assertEqual(self.post("restore", kind="favorite", token=favorite.json["undo"]).status_code, 200)
        self.assertEqual(self.browse()["version"], before)

    def test_old_undo_cannot_override_a_new_selection(self):
        result = self.post("remove", [1])
        ub.set_personal_membership(1, 1, "later", True)
        self.sql.commit()
        new_time = self.row(1).later_at
        self.assertEqual(self.post("restore", token=result.json["undo"]).status_code, 409)
        self.assertEqual(self.row(1).later_at, new_time)

    def test_finished_reread_and_accepted_completion(self):
        self.sql.add(ub.ComicHistory(user_id=1, book_id=1, format="cbz", visit=1, sequence=1, page=100,
                                     total=100, finished=True, updated_at=self.date))
        self.sql.commit()
        card = self.browse(filter="again")["cards"][0]
        self.assertEqual((card["id"], card["page"]), (1, 1))
        self.assertIn("source=collection", card["reader"])
        self.post("pin", [1])
        state = dict(visit=2, sequence=1, page=96, total=100, finished=False)
        self.assertTrue(home_history.save(1, 1, "cbz", state))
        self.sql.commit()
        self.assertEqual(self.browse(filter="rereading")["resume"]["page"], 96)
        self.assertEqual(self.browse(order="remaining")["first"]["id"], 1)
        self.assertFalse(home_history.save(1, 1, "cbz", dict(state, finished=True)))
        self.assertTrue(self.row(1).later_pinned)
        self.assertTrue(home_history.save(1, 1, "cbz", dict(state, finished=True, sequence=2)))
        self.sql.commit()
        row = self.row(1)
        self.assertEqual((row.later_at, row.later_rank, row.later_pinned), (None, None, None))
        self.assertEqual(self.browse("favorite", filter="done")["sequence"], [1])
        self.assertEqual(personal_shelves.ids(2)["later"], [1])

    def test_large_queue_anchor_survives_completion_and_offset_change(self):
        ids = range(7, 1007)
        self.sql.execute(db.Books.__table__.insert(), [
            dict(id=i, title="Comic %d" % i, sort="X", author_sort="A") for i in ids])
        self.sql.execute(db.Data.__table__.insert(), [
            dict(book=i, format="CBZ", name="Example", uncompressed_size=1) for i in ids])
        self.sql.execute(ub.PersonalShelf.__table__.insert(), [
            dict(user_id=1, book_id=i, later_at=self.date + timedelta(days=i)) for i in ids])
        self.sql.commit()
        initial = self.browse()
        sequence = initial["sequence"]
        self.assertLessEqual(len(sequence), 1000)
        self.assertEqual(sequence, list(range(1006, 1006 - len(sequence), -1)))
        self.assertEqual(initial["more_id"], sequence[-1] - 1)
        home_history.finish(1, sequence[0])
        self.sql.commit()
        after = self.browse(start=initial["more_id"])
        self.assertEqual(after["first"]["id"], initial["more_id"])
        self.assertEqual(after["cards"][0]["id"], initial["more_id"])
        self.assertNotIn(5, after["sequence"])

    def test_page_counts_are_scoped_to_account_and_current_book(self):
        self.sql.query(db.Books).filter_by(id=1).update({"uuid": "current"})
        for uid, uuid in [(1, "current"), (1, "previous"), (2, "current")]:
            self.sql.add(ub.PageFavorite(user_id=uid, book_id=1, book_uuid=uuid, format="CBZ",
                                         page=3, name="page3", revision="v", digest="d"))
        self.sql.commit()
        self.assertEqual(self.browse()["cards"][-1]["stars"], 1)
        self.config.config_content_thumbs_enabled = True
        with patch.object(page_gallery, "calibre_db", view.calibre_db):
            samples = self.browse("favorite")["samples"]
            self.assertEqual([s["title"] for s in samples], ["Example 1"])
            self.assertIn("book=1", samples[0]["url"])
        user = SimpleNamespace(id=1, is_anonymous=False, role_viewer=lambda: False)
        with patch.object(view, "current_user", user):
            data = self.browse("favorite")
            self.assertEqual(data["samples"], [])
            self.assertEqual(data["later_sequence"], [])
            self.assertEqual(data["sequence"], [])
            self.assertIsNone(data["first"])
            self.assertTrue(all(card["reader"] is None and card["stars"] == 0 for card in data["cards"]))

    def test_reading_sorts_by_remaining_pages_and_preserves_new_books(self):
        self.assertTrue(home_history.save(1, 1, "cbz", dict(visit=2, sequence=1, total=100, page=95, finished=False)))
        self.sql.commit()
        self.assertEqual(self.browse(order="remaining")["sequence"], [1, 2, 3, 4, 6])
        self.assertEqual(self.browse(filter="reading")["sequence"], [1])
        self.assertEqual(self.browse(filter="new")["sequence"], [6, 4, 3, 2])

    def test_sort_filter_pagination_and_readable_only(self):
        self.assertEqual(self.browse(order="short")["sequence"], [2, 3, 4, 1, 6])
        self.assertEqual(self.browse(filter="short")["sequence"], [3, 2])
        self.assertEqual(self.browse(filter="long", order="old")["sequence"], [1, 6])
        self.assertFalse(self.browse(filter="short")["custom"])
        self.assertEqual(self.browse("favorite")["sequence"], [2, 1])
        self.config.config_books_per_page = 2
        first = self.browse()
        self.assertEqual((first["pages"], first["total"], first["offset"]), (3, 6, 0))
        self.assertEqual([card["id"] for card in first["cards"]], [6, 5])
        self.assertIsNone(first["cards"][1]["reader"])
        self.assertEqual(first["cards"][-1]["down"], 4)
        second = self.browse(page=2)
        self.assertEqual(second["first"]["id"], 4)
        self.assertEqual(first["sequence"], [6, 4, 3, 2, 1])
        self.assertEqual(second["sequence"], first["sequence"])
        self.assertEqual(self.browse(page=2, order="short")["sequence"], [2, 3, 4, 1, 6])
        self.assertEqual((second["page_number"], second["offset"], second["cards"][0]["up"]), (2, 2, 5))
        self.assertEqual(self.browse(page=999)["page_number"], 3)
        self.assertEqual(self.browse(page=0)["page_number"], 1)
        self.assertEqual(self.browse(filter="reading")["total"], 0)
