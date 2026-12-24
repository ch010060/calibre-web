"""Private manual groups, using the synthetic attached Calibre library only."""
import unittest
from unittest.mock import patch

if __package__:
    from . import test_smart_filters as fixture
else:
    import test_smart_filters as fixture

from cps import shelf_center, shelf_groups, smart_filters, ub


class ShelfGroupsTest(unittest.TestCase):
    def setUp(self):
        base = fixture.SmartFiltersTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.sql, self.user = base.sql, base.user
        for model in (ub.SmartShelf, ub.ShelfPreference):
            model.__table__.create(self.sql.connection(), checkfirst=True)
        for module in (shelf_center, shelf_groups):
            patches = patch.multiple(module, current_user=self.user, calibre_db=smart_filters.calibre_db)
            patches.start()
            self.addCleanup(patches.stop)
        self.sql.add(ub.Shelf(id=4, name="Public", is_public=1, user_id=7))
        self.sql.add(ub.SmartShelf(id=5, name="Smart", user_id=7, rules_json='{"later":true}'))
        self.sql.add(ub.ShelfPreference(kind="manual", user_id=7, reference=self.sql.query(
            ub.Shelf).filter_by(id=2).one().uuid, position=0))
        self.sql.execute(ub.BookShelf.__table__.insert(), [dict(book_id=i, shelf=1, order=i) for i in [4, 5, 888]])
        self.sql.commit()
        base.app.testing = True
        base.app.add_url_rule("/groups", "groups", shelf_groups.handle, methods=["POST"])
        self.client = base.app.test_client()

    def post(self, action, ids=None, **kwargs):
        kwargs.setdefault("account", self.user.id)
        return self.client.post("/groups", json=dict(action=action, ids=[] if ids is None else ids, **kwargs))

    def test_account_and_want_list(self):
        later = self.sql.query(ub.PersonalShelf).filter_by(user_id=7, book_id=1)
        self.assertIsNotNone(later.one().later_at)
        for account in [8, "7", True, None]:
            self.assertEqual(self.post("update", [1], later=False, account=account).status_code, 403)
        self.assertEqual(self.client.post("/groups", json=dict(action="list")).status_code, 403)
        self.assertEqual(self.post("update", [1], later=0).status_code, 400)
        self.assertEqual(self.post("update", [1], later=False, add=[4]).status_code, 404)
        self.assertIsNotNone(later.one().later_at)
        self.assertEqual(self.post("update", [1], later=False, add=[1]).status_code, 200)
        self.assertIsNone(later.one().later_at)
        self.assertIsNotNone(later.one().favorite_at)
        self.assertEqual(self.post("update", [1, 3], later=True).status_code, 200)
        self.assertEqual(self.sql.query(ub.PersonalShelf).filter_by(user_id=7).filter(
            ub.PersonalShelf.later_at.isnot(None)).count(), 2)

    def test_partial_membership_and_privacy(self):
        res = self.post("list", [1, 2])
        self.assertEqual(res.headers["Cache-Control"], "private, no-store")
        self.assertEqual(res.json["shelves"], [
            dict(id=2, name="Shelf 2", count=1, selected=1),
            dict(id=1, name="Shelf 1", count=1, selected=1)])
        self.user.id = 8
        self.assertEqual([s["id"] for s in self.post("list").json["shelves"]], [3])
        self.user.is_anonymous = True
        self.assertEqual(self.post("list").status_code, 403)

    def test_create_and_order(self):
        res = self.post("create", [3, 1], name="  同人誌  ")
        key = res.json["created"]
        self.assertIn(dict(id=key, name="同人誌", count=2, selected=2), res.json["shelves"])
        links = self.sql.query(ub.BookShelf).filter_by(shelf=key).order_by(ub.BookShelf.order)
        self.assertEqual([(r.book_id, r.order) for r in links], [(3, 1), (1, 2)])
        for name in ["同人誌", "Shelf 1", "Smart"]:
            self.assertEqual(self.post("create", name=name).status_code, 409)
        self.assertEqual(self.post("create", name="空書架").status_code, 200)

    def test_delta_preserves_other_edits_and_retries(self):
        self.post("list", [1, 2])
        self.post("update", [3], add=[2])
        for _ in range(2):
            res = self.post("update", [1, 2], add=[1], remove=[2])
            self.assertEqual([(s["count"], s["selected"]) for s in res.json["shelves"]], [(1, 0), (2, 2)])
        self.assertEqual(self.sql.query(ub.BookShelf).filter_by(shelf=2).one().book_id, 3)
        self.assertEqual(self.sql.query(ub.BookShelf).filter_by(shelf=1, book_id=2).one().order, 889)
        self.assertEqual(self.sql.query(ub.BookShelf).filter_by(shelf=1).count(), 5)

    def test_atomic_rejection(self):
        for key in [3, 4, 5, 999]:
            self.assertEqual(self.post("update", [1], add=[key], remove=[1]).status_code, 404)
        for key in [4, 5, 888]:
            self.assertEqual(self.post("update", [2, key], add=[1]).status_code, 404)
            self.assertEqual(self.post("create", [key], name="Forbidden").status_code, 404)
        self.assertEqual(self.sql.query(ub.Shelf).count(), 4)
        self.assertEqual(self.sql.query(ub.BookShelf).filter_by(shelf=1, book_id=1).count(), 1)
        self.assertEqual(self.sql.query(ub.BookShelf).filter_by(shelf=1, book_id=2).count(), 0)

    def test_invalid_requests(self):
        for ids in [[], [1, 1], "1", [True], [2**63], [-1], [{}], list(range(1, 502))]:
            self.assertEqual(self.post("update", ids, add=[1]).status_code, 400)
        for params in [dict(add=[True]), dict(remove="2"), dict(add=[1], remove=[1]), dict(user_id=8)]:
            self.assertEqual(self.post("update", [1], **params).status_code, 400)
        for name in ["", " ", "X" * 101, "x\n", 2]:
            self.assertEqual(self.post("create", name=name).status_code, 400)
        self.assertEqual(self.post("drop").status_code, 400)
        self.assertEqual(self.client.get("/groups").status_code, 405)
