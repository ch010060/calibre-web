"""Check AI facets against synthetic books, including stale or forbidden matches."""

import unittest

if __package__:
    from . import test_advanced_preferences as fixture
    from . import test_advanced_history as history
else:
    import test_advanced_preferences as fixture
    import test_advanced_history as history

from cps import advanced_preferences, db, smart_filters, ub


def add_tag(session, book, tag, state="accepted", uuid=None):
    name = session.query(db.Tags.name).filter_by(id=tag).scalar()
    session.add(ub.AITag(book_id=book, book_uuid=uuid or str(book), tag_id=tag, tag_name=name, state=state))


class AITagSearchTest(unittest.TestCase):
    def setUp(self):
        base = fixture.AdvancedTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.user, self.sql, self.action = base.user, base.sql, base.action
        self.sql.execute(db.Tags.__table__.insert(), dict(id=8, name="New"))
        add_tag(self.sql, 1, 1)  # Already tagged manually.
        add_tag(self.sql, 2, 3, "pending")
        add_tag(self.sql, 2, 8, "promoted")
        add_tag(self.sql, 3, 3)
        add_tag(self.sql, 3, 1, uuid="prior-edition")
        add_tag(self.sql, 3, 2)  # Denied tag on an otherwise visible book.
        add_tag(self.sql, 4, 3)  # Archived.
        add_tag(self.sql, 5, 3)  # Book denied through its original tags.
        self.sql.commit()

    def test_live_counts_match_results_and_manual_precedence(self):
        tags = {row["name"]: row for row in advanced_preferences.catalog()}
        self.assertNotIn("Hidden", tags)
        self.assertEqual(tags["Blue"]["count"], 2)
        self.assertEqual(tags["Bluebird"]["count"], 2)
        self.assertEqual(tags["Bluebird"]["manualCount"], 1)
        self.assertEqual(tags["New"]["manualCount"], 0)
        for flag, total in (("0", 1), ("1", 2)):
            counts = self.action("counts", values=dict(ai_tags=flag))
            self.assertEqual(counts["counts"]["3"], total)
            self.assertNotIn("2", counts["counts"])
        for term, expected in [
                (dict(include_tag=["3"]), [1]),
                (dict(include_tag=["3"], ai_tags="0"), [1]),
                (dict(include_tag=["3"], ai_tags="1"), [1, 3]),
                (dict(include_tag=["3", "1"], ai_tags="1"), [1]),
                (dict(include_tag=["3"], exclude_tag=["1"], ai_tags="1"), [3]),
                (dict(exclude_tag=["3"], ai_tags="1"), [2]),
                (dict(include_tag=["8"], ai_tags="1"), [2]),
                (dict(include_tag=["8"], ai_tags="0"), [])]:
            books = smart_filters.query({"advanced": term}).order_by(db.Books.id)
            self.assertEqual([b.id for b in books], expected)
            counts = self.action("counts", values=term)
            self.assertEqual(counts["total"], len(expected))
            self.assertEqual(counts["steps"][-1], len(expected))

    def test_scope_validation_and_saved_search(self):
        self.assertEqual(smart_filters.normalize({"advanced": {"ai_tags": "1"}}), {})
        self.action("save", 400, revision="0", pinned=False, name="Empty", values={"ai_tags": "1"})
        for invalid in ("", "true", True, 1, ["1"], None):
            self.action("counts", 400, values=dict(ai_tags=invalid))
        self.action("counts", 400, values=dict(ai_tags="1", include_tag=["2"]))
        values = dict(ai_tags="1", include_tag=["3"])
        saved = self.action("save", revision="0", pinned=False, name="Combo", values=values)
        loaded = self.action("load", id=saved["personal"]["presets"][0]["id"])
        self.assertEqual(loaded["values"], values)
        self.user.is_anonymous = True
        self.assertEqual(self.action("counts", values=values)["total"], 1)

    def test_saved_search_rechecks_current_annotations(self):
        values = dict(ai_tags="1", include_tag=["8"])
        saved = self.action("save", revision="0", pinned=False, name="New", values=values)
        key = saved["personal"]["presets"][0]["id"]
        self.assertEqual(self.action("load", id=key)["values"], values)
        self.sql.query(ub.AITag).filter_by(tag_id=8).update({"state": "pending"})
        self.sql.commit()
        self.action("load", 400, id=key)
        self.sql.execute(db.books_tags_link.insert(), dict(book=3, tag=8))
        self.sql.commit()
        loaded = self.action("load", id=key)["values"]
        self.assertEqual([b.id for b in smart_filters.query({"advanced": loaded})], [3])


class AITagHistoryTest(unittest.TestCase):
    def test_history_replays_only_the_selected_scope(self):
        base = history.AdvancedHistoryTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        base.submit(include_tag=["1"])
        legacy = base.only_item()
        add_tag(base.sql, 3, 1)
        base.sql.commit()
        base.submit(include_tag=["1"], ai_tags="1")
        item = base.recent()[0]
        self.assertEqual(item["count"], 3)
        base.submit(history_id=legacy["id"])
        self.assertEqual([row["count"] for row in base.recent()], [2, 3])
        base.sql.query(ub.AITag).update({"state": "pending"})
        base.sql.commit()
        self.assertEqual(base.submit(history_id=item["id"])["filters"]["ai_tags"], "1")
        self.assertEqual([row["count"] for row in base.recent()], [2, 2])
