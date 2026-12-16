"""Regression checks for account settings and authorized facet counts. Synthetic books only."""

import unittest
from unittest.mock import patch

if __package__:
    from . import test_smart_filters as fixture
else:
    import test_smart_filters as fixture

from cps import advanced_preferences as prefs, db, search, smart_filters, ub


class AdvancedTest(unittest.TestCase):
    def setUp(self):
        base = fixture.SmartFiltersTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.user = base.user
        self.user.preferred_tags = "Bluebird, Unknown"
        self.sql = base.sql
        ub.AdvancedPreferences.__table__.create(self.sql.connection(), checkfirst=True)
        for i, name in enumerate(("Bluebird", "角色:Blue", "翻譯者:測試翻譯", "翻譯者:測試汉化组", "Work:Name"), 3):
            self.sql.execute(db.Tags.__table__.insert(), dict(id=i, name=name))
            self.sql.execute(db.books_tags_link.insert(), dict(book=1, tag=i))
        self.sql.commit()
        overrides = patch.multiple(prefs, current_user=self.user, calibre_db=smart_filters.calibre_db)
        overrides.start()
        self.addCleanup(overrides.stop)
        lang = patch.object(search, "_", lambda s, **kw: s % kw)
        lang.start()
        self.addCleanup(lang.stop)
        base.app.add_url_rule("/options", "options", search.advanced_options.__wrapped__, methods=["POST"])
        self.client = base.app.test_client()

    def action(self, action, status=200, **values):
        response = self.client.post("/options", json=dict(action=action, **values))
        self.assertEqual(response.status_code, status)
        self.assertIn("no-store", response.headers["Cache-Control"])
        return response.get_json()

    def test_legacy_names_order_and_clear(self):
        tags = prefs.catalog()
        self.assertNotIn("Hidden", [tag["name"] for tag in tags])
        self.assertEqual(next(t["label"] for t in tags if t["id"] == "7"), "Work:Name")
        data = prefs.initial(tags)
        self.assertEqual(data["pins"], ["3"])
        self.assertEqual(data["missing"], 1)
        self.assertEqual(self.sql.query(ub.AdvancedPreferences).count(), 0)
        values = dict(scope="name", fold=True, rules=[], revision="0", pins=["4", "1"])
        self.action("settings", **values)
        self.assertEqual(prefs.initial(tags)["pins"], ["4", "1"])
        self.action("settings", 409, **values)
        values.update(revision=prefs.initial(tags)["revision"], pins=[], clear_missing=True)
        self.action("settings", **values)
        self.assertEqual(prefs.initial(tags)["pins"], [])
        self.assertEqual(prefs.initial(tags)["missing"], 0)

    def test_partial_matching_and_exceptions(self):
        data = dict(pins=["5"], rules=[dict(text=t, enabled=True) for t in ("翻譯", "漢化組", "ＢＩＲＤ")],
                    scope="name", fold=True)
        response = self.action("preview", **data)
        self.assertCountEqual(response["hidden"], ["3", "6"])
        self.assertEqual(response["matches"][0], ["5"])
        data.update(scope="full", pins=[], fold=False)
        self.assertCountEqual(self.action("preview", **data)["matches"][0], ["5", "6"])
        data.update(scope="name")
        self.assertEqual(self.action("preview", **data)["matches"][1], [])
        data["rules"][0]["enabled"] = False
        self.assertEqual(self.action("preview", **data)["hidden"], ["3"])
        self.assertEqual(self.sql.query(ub.AdvancedPreferences).count(), 0)

    def test_counts_and_visibility(self):
        for term in ({}, {"include_tag": ["1", "3"]}, {"exclude_tag": ["1"]},
                     {"include_shelf": ["1"], "include_tag": ["1"]},
                     {"author_name": "A1", "read_status": "True", "exclude_tag": ["3"]}):
            result = self.action("counts", values=term)
            matches = smart_filters.query({"advanced": term})
            self.assertEqual(result["total"], matches.count())
            self.assertEqual(result["steps"][-1], matches.count())
            for tag in prefs.catalog():
                expected = matches.filter(db.Books.tags.any(db.Tags.id == int(tag["id"]))).count()
                self.assertEqual(result["counts"].get(tag["id"], 0), expected)
        self.assertEqual(self.action("counts", values={"include_tag": ["1", "3"]})["steps"], [3, 2, 1])
        self.action("counts", 400, values={"include_tag": ["2"]})
        self.action("counts", 400, values={"include_shelf": ["3"]})

    def test_combinations_are_personal_and_revalidated(self):
        values = dict(book_title="Book", include_shelf=["1"], include_tag=["1"])
        state = self.action("save", name="First", values=values, pinned=False, revision="0")["personal"]
        key = state["presets"][0]["id"]
        self.assertEqual(self.action("load", id=key)["values"], values)
        self.user.id = 8
        self.assertFalse(prefs.initial(prefs.catalog())["presets"])
        self.action("load", 400, id=key)
        self.action("delete", 400, id=key, revision="0")
        self.user.id = 7
        self.sql.query(ub.Shelf).filter_by(id=1).update({"uuid": "replacement"})
        self.sql.commit()
        self.action("load", 400, id=key)
        self.assertFalse(self.action("delete", revision=state["revision"], id=key)["personal"]["presets"])

    def test_manage_presets(self):
        state = {"revision": "0"}
        def edit(action, **values):
            state.update(self.action(action, revision=state["revision"], **values)["personal"])
            return [row["name"] for row in state["presets"]]
        edit("save", name="A", values={"book_title": "One"}, pinned=False)
        key = state["presets"][0]["id"]
        edit("save", name="B", values={"include_tag": ["3"]}, pinned=False)
        self.assertEqual(edit("move", direction="up", id=key), ["A", "B"])
        self.assertEqual(edit("rename", id=key, name="C"), ["C", "B"])
        self.assertEqual(edit("pin", id=key, pinned=True), ["C", "B"])
        edit("save", name="C", id=key, values={"comment": "New"}, pinned=True)
        self.assertEqual(self.action("load", id=key)["values"], {"comment": "New"})

    def test_invalid_or_anonymous(self):
        self.action("settings", 400, revision="0", scope="name", pins=["2"], rules=[], fold=True)
        self.action("save", 400, revision="0", name="Test", values={}, pinned=True)
        self.action("save", 400, revision="0", name="Test", values={"include_shelf": ["3"]}, pinned=True)
        self.user.is_anonymous = True
        self.assertIsNone(prefs.initial([]))
        self.action("settings", 403)
