"""Gallery progress and discovery with isolated metadata and account databases."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import text

if __package__:
    from . import test_personal_home as fixture
else:
    import test_personal_home as fixture

from cps import collections_view, constants, creator_directory, creator_identity, creator_merges
from cps import gallery_context as gallery, home_history, ub


class GalleryContextTest(TestCase):
    def setUp(self):
        base = fixture.HomeTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.db, self.engine = base.session, base.engine
        self.request = base.client.application.test_request_context
        self.denied = base.denied
        self.root = base.root
        self.date = datetime(2026, 1, 1)
        self.book = SimpleNamespace(id=3, authors=[SimpleNamespace(id=3, name="Test writer 3")], tags=[])
        for p in (patch.object(gallery, "config", SimpleNamespace()),
                  patch.object(collections_view, "_page_counts", lambda keys: {key: 66 for key in keys}),
                  patch.object(home_history, "config", SimpleNamespace(config_read_column=0))):
            p.start()
            self.addCleanup(p.stop)

    def history(self, key, page, visit=1, finished=False):
        self.db.add(ub.ComicHistory(user_id=1, book_id=key, format="cbz", visit=visit, sequence=1,
                                    page=page, total=66, updated_at=self.date, finished=finished))

    def topics(self, keys):
        with self.engine.begin() as conn:
            for i, name in enumerate(["角色:雪", "原作:星空", "分類:短篇", "其他:全彩", "男性:雪"], 1):
                if i != 5:
                    self.book.tags.append(SimpleNamespace(id=i, name=name))
                conn.execute(text("INSERT INTO tags VALUES(:i,:name)"), dict(i=i, name=name))
            for key in keys:
                for tag in ([2, 3, 4, 5] if key == 7 else [1, 2, 3, 4]):
                    conn.execute(text("INSERT INTO books_tags_link VALUES(:k,:t)"), dict(k=key, t=tag))

    def test_legacy_and_new_progress_are_account_and_format_scoped(self):
        self.book.id = 1  # The home fixture has a zero-based CBZ bookmark at 6.
        with self.request(), patch.object(home_history, "_page_counts", side_effect=AssertionError):
            self.assertEqual(gallery.summary(self.book, "cbz"), dict(page=7, total=66, status="reading", when=None))
            self.assertEqual(gallery.summary(self.book, "cbr")["status"], "new")
            self.history(1, 66, finished=True)
            self.db.commit()
            self.assertEqual(gallery.summary(self.book, "cbz")["status"], "done")
            self.db.add(ub.PersonalShelf(user_id=1, book_id=1, later_at=self.date))
            self.db.commit()
            self.assertEqual(gallery.summary(self.book, "cbz")["status"], "again")
            self.history(1, 28, visit=2)
            self.db.commit()
            self.assertEqual(gallery.summary(self.book, "cbz"),
                             dict(page=28, total=66, status="rereading", when="2026-01-01T00:00:00Z"))
        self.db.query(ub.User).filter_by(id=2).update(dict(role=constants.ROLE_VIEWER))
        self.db.commit()
        with self.request(headers={"X-Account": "2"}):
            self.assertEqual(gallery.summary(self.book, "cbz"), dict(page=1, total=66, status="new", when=None))

    def test_no_estimates_or_side_effects(self):
        with self.request(), patch.object(collections_view, "_page_counts", return_value={}):
            self.assertEqual(gallery.summary(self.book, "cbz"), dict(page=1, total=None, status="new", when=None))
            self.assertIsNone(gallery.summary(self.book, "epub"))
            self.assertEqual(self.db.query(ub.ComicHistory).count(), 0)
            self.assertEqual(self.db.query(ub.Bookmark).count(), 1)
        with self.request(headers={"X-Account": "2"}):
            self.assertIsNone(gallery.summary(self.book, "cbz"))
            self.assertEqual(gallery.related(self.book), dict(authors=[], similar=[]))

    def test_author_order_visibility_strict_reasons_and_no_padding(self):
        self.topics([3, 4, 7, 8, 9, 10])
        with self.engine.begin() as conn:
            conn.execute(text("INSERT INTO books_authors_link VALUES(4,3),(5,3),(6,3),(11,3),(33,3)"))
        self.db.add(ub.PersonalShelf(user_id=1, book_id=4, later_at=self.date))
        self.history(5, 28)
        self.history(6, 66, finished=True)
        self.db.add_all([ub.HomeSignal(user_id=1, book_id=8, dismissed=True),
                         ub.HomeSignal(user_id=1, book_id=9, reduced=True),
                         ub.HomeSignal(user_id=2, book_id=10, hidden=True)])
        self.db.commit()
        with self.request():
            data = gallery.related(self.book)
            group, = data["authors"]
            self.assertEqual(group["count"], 4)
            self.assertEqual([b["id"] for b in group["books"]], [4, 5, 11, 6])
            self.assertEqual(group["books"][1]["page"], 28)
            similar, = data["similar"]
            self.assertEqual(similar["id"], 10)
            self.assertEqual(set(similar["reason"].split(" · ")), {"角色:雪", "原作:星空"})
            self.denied.update([4, 10])
            data = gallery.related(self.book)
            self.assertEqual(data["similar"], [])
            self.assertEqual(data["authors"][0]["count"], 3)
            self.denied.add(3)
            self.assertEqual(gallery.related(self.book), dict(authors=[], similar=[]))
            self.assertEqual(self.db.query(ub.HomeSignal).count(), 3)

    def test_merge_and_undo_update_gallery_and_search_together(self):
        path = self.root / "creators.v2.db"

        def person(name, books, aliases=()):
            return dict(name=name, books=books, kind="作者", aliases=aliases, related=[], primary=[], urls=[])

        profiles = {"a3": person("Artist", [3, 5]), "a4": person("Writer", [4, 5], ["Pen Name"]),
                    "a6": person("Artist", [6], ["Writer"]),
                    "g1": dict(person("Studio", [3, 4, 5, 6, 7]), kind="社團")}
        books = {str(k): dict(uuid=f"book-{k}", credits=[[a, profiles[a]["name"]] for a in keys],
                              circles=["g1"]) for k, keys in
                 [(3, ["a3"]), (4, ["a4"]), (5, ["a3", "a4"]), (6, ["a6"]), (7, ["a4"])]}
        books["7"]["uuid"] = "retired"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("PRAGMA user_version=1")
            conn.execute("CREATE TABLE directory(key, value)")
            for name, obj in dict(profiles=profiles, books=books, original={"3": "a3", "4": "a4"}).items():
                conn.execute("INSERT INTO directory VALUES(?, ?)", (name, json.dumps(obj)))

        def related_ids():
            group, = gallery.related(self.book)["authors"]
            return [b["id"] for b in group["books"]]

        with self.request(), patch.object(creator_directory, "location", return_value=path), \
                patch.object(creator_directory, "calibre_db", gallery.personal_home.calibre_db), \
                patch.object(creator_directory, "allowed", return_value=True) as allowed, \
                patch.object(creator_merges, "require_admin"):
            self.assertEqual(related_ids(), [5])
            self.assertEqual(creator_identity.book_ids("Pen Name"), {4, 5})
            self.assertTrue(creator_identity.ambiguous("Writer", "作者"))
            self.assertEqual(creator_identity.book_ids("Writer", "作者"), {4, 5})
            self.assertFalse(creator_identity.book_ids("Artist", "作者"))
            self.assertEqual(creator_identity.book_ids("Studio", "社團"), {3, 4, 5, 6})
            self.assertFalse(creator_identity.book_ids("Studio", "作者"))
            info = creator_merges.preview(creator_directory.catalog(), "a3", ["a4"])
            op = creator_merges.merge("a3", ["a4"], info["version"])
            self.assertEqual(related_ids(), [5, 4])
            self.assertEqual(creator_identity.author_book_ids(4), {3, 4, 5})
            self.assertEqual(creator_identity.book_ids("pen　NAME"), {3, 4, 5})
            self.denied.add(4)
            self.assertEqual(related_ids(), [5])
            self.assertEqual(creator_identity.book_ids("Pen Name"), {3, 5})
            self.denied.clear()
            creator_merges.undo(op)
            self.assertEqual(related_ids(), [5])
            self.assertEqual(creator_identity.book_ids("Pen Name"), {4, 5})
            allowed.return_value = False
            self.assertFalse(creator_identity.book_ids("Writer"))
            self.assertFalse(creator_identity.revision())

    def test_hidden_tags_are_not_a_recommendation_reason(self):
        self.topics([3, 4])
        with self.request(), patch.object(gallery.advanced_preferences, "gallery_tags", return_value=dict(
                tags=[dict(id="1", group="角色", hidden=True), dict(id="2", group="原作", hidden=False)])):
            self.assertEqual(gallery.related(self.book)["similar"], [])

    def test_multi_author_cap_and_generic_names(self):
        self.book.authors.extend([SimpleNamespace(id=1, name="Magazine"), SimpleNamespace(id=5, name="Writer 5")])
        with self.engine.begin() as conn:
            conn.execute(text("INSERT INTO books_authors_link SELECT id, 3 FROM books WHERE id>3"))
            conn.execute(text("INSERT INTO books_authors_link VALUES(3,1),(3,5),(8,5)"))
        with self.request():
            first, second = gallery.related(self.book)["authors"]
            self.assertEqual((first["id"], first["count"], len(first["books"])), (3, 29, 24))
            self.assertEqual((second["id"], second["count"]), (5, 2))
            self.assertEqual([b["id"] for b in second["books"]], [8, 5])
