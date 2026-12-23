"""Activity never substitutes for the bookmark, nor a bookmark for time."""
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import text

if __package__:
    from . import test_database_maintenance as maintenance, test_page_favorites as fixtures
else:
    import test_database_maintenance as maintenance
    import test_page_favorites as fixtures

from cps import db, home_history, library_progress, ub, web
from cps import reading_activity as activity


class ActivityTest(TestCase):
    def setUp(self):
        fixture = fixtures.PageFavoritesTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.client = fixture.client
        app = self.client.application
        app.add_url_rule("/activity/<int:book_id>/<book_format>", view_func=web.reading_activity_api,
                         methods=["GET", "POST"])
        app.add_url_rule("/stats", view_func=web.reading_stats_api)
        self.session = fixture.session
        self.session.execute(text("ATTACH ':memory:' AS calibre"))
        db.Base.metadata.create_all(self.session.connection())
        self.session.execute(db.Books.__table__.insert(), dict(id=1, title="Test", uuid="synthetic"))
        self.session.execute(db.Data.__table__.insert(), dict(
            book=1, format="CBZ", name="demo", uncompressed_size=1))
        self.session.commit()
        self.library = SimpleNamespace(session=self.session, common_filters=lambda: True,
                                       get_filtered_book=lambda key: fixture.book if key == 1 else None)
        for obj, name, value in ((web, "calibre_db", self.library), (activity, "calibre_db", self.library),
                                 (home_history, "config", SimpleNamespace(config_read_column=0))):
            mock = patch.object(obj, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.midnight = int(datetime(2025, 1, 2, tzinfo=activity.TAIPEI).timestamp()) * 1000
        self.form = dict(account=1, revision=web.archive_version(fixture.path), total=24, device="phone",
                         mode="single", sequence=1, visit=(self.midnight - 100000) * 1000,
                         segments=json.dumps([[self.midnight, self.midnight + 10000, [1]]]))

    def send(self, uid=1, edition="synthetic", **changes):
        return self.client.post("/activity/1/CBZ", query_string=dict(edition=edition),
                                headers={"X-Account": str(uid)}, data=dict(self.form, **changes)).status_code

    def stats(self, uid=1, dates="from=2025-01-01&to=2025-01-02"):
        return self.client.get("/stats?" + dates, headers={"X-Account": str(uid)})

    def test_overlap_replay_and_out_of_order(self):
        t = self.midnight
        self.assertEqual(self.send(sequence=2), 201)
        self.assertEqual(self.send(), 201)
        self.assertEqual(self.send(), 201)
        self.assertEqual(self.send(device="desktop"), 409)
        self.assertEqual(self.send(device="tablet", mode="double", visit=t * 1000,
                                   segments=json.dumps([[t + 5000, t + 15000, [1, 2]]])), 201)
        self.assertEqual(self.send(device="desktop", mode="strip", visit=t * 1000 + 1,
                                   segments=json.dumps([[t + 8000, t + 20000, [2]],
                                                        [t + 9000, t + 21000, [24]]])), 201)
        self.assertEqual(self.session.query(ub.ReadingActivity).count(), 4)
        result = self.stats()
        self.assertTrue(result.cache_control.private and result.cache_control.no_store)
        self.assertEqual(result.json["daily"], [dict(date="2025-01-02", active_ms=21000, books=1,
                                                    unique_pages=3, sessions=1)])
        self.assertEqual(self.stats(2).json["active_ms"], 0)
        self.assertEqual(self.session.query(ub.Bookmark).count(), 0)
        self.assertEqual(result.json["library"]["marked_read"], 0)

    def test_midnight_idle_gap_and_repeat(self):
        t = self.midnight
        self.assertEqual(self.send(segments=json.dumps([[t - 4000, t + 2000, [5]],
                                                       [t + 1802000, t + 1804000, [5]]])), 201)
        result = self.stats().json
        self.assertEqual([r["active_ms"] for r in result["daily"]], [4000, 4000])
        self.assertEqual((result["active_ms"], result["sessions"], result["unique_pages"]), (8000, 3, 1))
        self.assertEqual(self.stats(dates="from=2025-01-02&to=2025-01-02").json["active_ms"], 4000)

    def test_invalid_and_stale(self):
        t = self.midnight
        for uid in (0, 3):
            self.assertEqual(self.stats(uid).status_code, 403)
            self.assertEqual(self.send(uid, account=uid), 403)
        self.assertEqual(self.send(2), 403)
        self.assertEqual(self.send(edition="old"), 404)
        self.assertEqual(self.send(revision="stale"), 412)
        self.assertEqual(self.send(total=0), 422)
        for data in ([], [None], [[t, t + 999, [1]]], [[t, t + 120001, [1]]],
                     [[t, t + 3000, [True]]], [[t, t + 3000, [25]]], [[t, t + 3000, []]],
                     [[t, t + 3000, [1]]] * 101):
            self.assertEqual(self.send(segments=json.dumps(data)), 422)
        self.assertEqual(self.send(visit=t * 1000 + 1000), 422)
        self.assertEqual(self.stats(dates="from=invalid").status_code, 400)
        self.assertEqual(self.stats(dates="from=2023-12-31&to=2025-01-01").status_code, 400)
        self.assertEqual(self.session.query(ub.ReadingActivity).count(), 0)

    def test_stale_custom_total_does_not_drop_current_archive_pages(self):
        t = self.midnight
        with patch.object(library_progress, "_page_counts", return_value={1: 1}) as counts:
            self.assertEqual(self.send(total=2, segments=json.dumps([[t, t + 2000, [2]]])), 201)
            self.assertEqual(self.stats().json["unique_pages"], 1)
            counts.assert_not_called()

    def test_refresh_after_csrf_rejection_is_private_and_account_bound(self):
        from flask_wtf.csrf import CSRFProtect
        CSRFProtect(self.client.application)
        self.assertEqual(self.send(csrf_token="expired"), 400)
        url = "/activity/1/CBZ?edition=synthetic"
        self.assertEqual(self.client.get(url, headers={"X-Reader-Account": "2"}).status_code, 403)
        fresh = self.client.get(url, headers={"X-Reader-Account": "1"})
        self.assertTrue(fresh.cache_control.no_store)
        self.assertEqual(self.send(csrf_token=fresh.json["token"]), 201)
        self.assertEqual(self.session.query(ub.ReadingActivity).count(), 1)

    def test_visibility_edition_and_manual_status(self):
        self.session.add(ub.ReadBook(user_id=1, book_id=1, read_status=1, completed_via="manual"))
        self.session.commit()
        metrics = self.stats().json
        self.assertEqual(metrics["library"]["sources"], {"manual": 1})
        self.assertEqual(metrics["active_ms"], 0)
        self.assertEqual(self.send(), 201)
        self.library.common_filters = lambda: False
        self.assertEqual(self.stats().json["books"], 0)
        self.library.common_filters = lambda: True
        self.assertEqual(self.stats().json["books"], 1)
        self.session.query(db.Books).update(dict(uuid="replacement"))
        self.assertEqual(self.stats().json["books"], 0)
        self.session.query(db.Books).delete()
        self.assertEqual(self.stats().json["active_ms"], 0)
        self.assertEqual(self.session.query(ub.ReadingActivity).count(), 1)

    def test_reader_and_manual_marks_do_not_manufacture_activity(self):
        from cps import helper
        from flask_login import current_user
        with self.client.application.test_request_context(headers={"X-Account": "1"}), \
                patch.object(helper, "config", SimpleNamespace(config_read_column=0)):
            self.assertEqual(current_user.id, 1)
            helper.edit_book_read_status(1, read_status=True, from_reader=True)
            helper.edit_book_read_status(1, read_status=True)
            self.assertEqual(self.session.query(ub.ReadBook).one().completed_via, "reader")
            helper.edit_book_read_status(1, read_status=False)
            self.assertIsNone(self.session.query(ub.ReadBook).one().completed_via)
            helper.edit_book_read_status(1, read_status=True)
            self.assertEqual(self.session.query(ub.ReadBook).one().completed_via, "manual")
        self.assertEqual(self.stats().json["active_ms"], 0)

    def test_daily_only_cleans_verified_removals_after_backup(self):
        fixture = maintenance.DatabaseMaintenanceTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.enable_daily()
        with closing(sqlite3.connect(fixture.app)) as conn, conn:
            conn.execute("INSERT INTO reading_activity(book_id) VALUES (1),(4),(99)")
        with patch.object(maintenance.dbm.library_history, "known_ids", return_value={1, 4}):
            report, _ = maintenance.dbm.maintain(*fixture.args, "daily")
        self.assertTrue(report["backup"])
        self.assertEqual(report["counts"]["reading_activity"], 1)
        with closing(sqlite3.connect(fixture.app)) as conn:
            self.assertEqual(conn.execute("SELECT book_id FROM reading_activity ORDER BY book_id").fetchall(),
                             [(1,), (99,)])
