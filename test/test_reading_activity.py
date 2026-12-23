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
        app.add_url_rule("/stats-settings", view_func=web.reading_stats_settings, methods=["POST"])
        app.add_url_rule("/book/<int:book_id>", "web.show_book", web.show_book)
        app.add_url_rule("/cover/<int:book_id>", "web.get_cover", web.get_cover)
        app.add_url_rule("/read/<int:book_id>/<book_format>", "web.read_book", web.read_book)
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
        for data in ([], [None], [[t, t + 499, [1]]], [[t, t + 120001, [1]]],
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

    def detailed(self, uid=1, dates="from=2025-01-02&to=2025-01-02"):
        return self.stats(uid, dates + "&details=1").json

    def test_short_comic_and_cross_device_overlap(self):
        t = self.midnight
        def read(start):
            return json.dumps([[start + i * 800, start + (i + 1) * 800, [i + 1]] for i in range(26)])
        self.assertEqual(self.send(total=26, segments=read(t)), 201)
        self.assertEqual(self.send(total=26, visit=t * 1000, device="desktop", segments=read(t)), 201)
        self.assertEqual(self.send(total=26, sequence=2, segments=read(t + 3600000)), 201)
        result = self.detailed()
        self.assertEqual((result["views"], result["unique_pages"], result["active_ms"]), (52, 26, 41600))
        self.assertEqual((result["completions"], result["rereads"], result["revisits"]), (2, 1, 1))
        for field in ("devices", "types", "modes", "lengths", "hours", "works"):
            self.assertEqual(sum(item["active_ms"] for item in result[field]), 41600)
            self.assertEqual(sum(item["views"] for item in result[field]), 52)
        self.assertEqual(result["lengths"][0]["name"], "17–32 頁")
        self.assertEqual(self.detailed(2)["works"], [])
        self.library.common_filters = lambda: False
        self.assertEqual(self.detailed()["works"], [])
        self.assertEqual(self.stats(2, "details=1&account=1").status_code, 409)

    def test_no_finish_for_jumps_or_mixed_revisions(self):
        from cps.reading_insights import measure
        day = date(2025, 1, 2)
        t = self.midnight
        def item(index, pages, revision="v1"):
            a = t + index * 1000
            return (a, a + 800, 1, "cbz", revision, 5, "tablet", "double", 1, pages)
        events = [item(0, [1, 2]), item(1, [5])]
        self.assertEqual(measure(events, day, day)[0]["completions"], 0)
        events.append(item(2, [4, 5], "v2"))
        self.assertEqual(measure(events, day, day)[0]["completions"], 0)
        events.append(item(3, [4, 5]))
        self.assertEqual(measure(events, day, day)[0]["completions"], 1)

    def test_finish_when_another_reader_is_lingering_on_the_last_page(self):
        from cps.reading_insights import measure
        t = self.midnight
        day = date(2025, 1, 2)
        events = [(t, t + 10000, 1, "cbz", "v1", 5, "desktop", "single", 1, [5])]
        events.extend((t + i * 800, t + (i + 1) * 800, 1, "cbz", "v1", 5, "phone", "single", 2, [i])
                      for i in range(1, 6))
        result = measure(events, day, day)[0]
        self.assertEqual((result["active_ms"], result["views"], result["completions"]), (10000, 5, 1))
        single = [(t + ms, t + ms + 1000, 1, "cbz", "v2", 1, "phone", "single", ms, [1])
                  for ms in (0, 500, 1000)]
        result = measure(single, day, day)[0]
        self.assertEqual((result["views"], result["completions"], result["rereads"]), (1, 1, 0))

    def test_reread_with_first_page_open_in_another_tab(self):
        t = self.midnight
        # Same device class, two different visits. An overlapping flush in
        # the stationary tab must not restart the cycle after the second read.
        self.assertEqual(self.send(total=5, segments=json.dumps([
            [t, t + 10000, [1]], [t + 9500, t + 12000, [1]]])), 201)
        turns = [[t + i * 800, t + (i + 1) * 800, [1 + (i - 1) % 5]] for i in range(1, 11)]
        self.assertEqual(self.send(total=5, visit=t * 1000, segments=json.dumps(turns)), 201)
        self.assertEqual(self.send(total=5, visit=t * 1000, sequence=2, segments=json.dumps([
            [t + 10000, t + 11000, [2, 3, 5]]])), 201)
        result = self.detailed()
        self.assertEqual((result["completions"], result["rereads"]), (2, 1))
        self.assertEqual((result["active_ms"], result["views"], result["unique_pages"]), (12000, 12, 5))

    def test_same_page_in_distinct_archives_shares_time_not_views(self):
        from cps.reading_insights import measure
        t = self.midnight
        day = date(2025, 1, 2)
        events = [(t + 800 * i, t + 800 * (i + 1), 1, fmt, rev, 5, "tablet", "single", 1, [i + 1])
                  for fmt, rev in (("cbz", "v1"), ("cbz", "v2"), ("cbr", "v2")) for i in range(5)]
        result, _, views = measure(events + events, day, day)
        self.assertEqual((result["books"], result["active_ms"], result["completions"]), (1, 4000, 3))
        self.assertEqual((result["views"], result["unique_pages"]), (15, 15))
        self.assertEqual(views[1, "cbz", "v2", 5], 1)
        self.assertEqual(self.send(), 201)
        with patch.object(web, "archive_version", return_value="replacement"):
            self.assertEqual(self.send(visit=t * 1000, revision="replacement"), 201)
        for summary in (self.stats().json, self.detailed()):
            self.assertEqual((summary["unique_pages"], summary["daily"][0]["unique_pages"]), (2, 2))
            self.assertEqual((summary["books"], summary["active_ms"]), (1, 10000))

    def test_last_canvas_before_bottom_counts_time_but_not_completion(self):
        t = self.midnight
        data = json.dumps([[t, t + 900, [1, 2, 3]], [t + 900, t + 1900, [4]]])
        for bad in ("[true]", "[0]", "[2]", "null", "x"):
            self.assertEqual(self.send(total=4, segments=data, partial_ends=bad), 422)
        self.assertEqual(self.send(total=4, segments=data, partial_ends="[1]"), 201)
        self.assertEqual(self.send(total=4, segments=data), 409)
        result = self.detailed()
        self.assertEqual((result["completions"], result["views"], result["active_ms"]), (0, 4, 1900))
        self.assertEqual(self.send(total=4, sequence=2, segments=json.dumps([[t + 1400, t + 2500, [4]]])), 201)
        result = self.detailed()
        self.assertEqual((result["completions"], result["views"], result["active_ms"]), (1, 4, 2500))

    def test_coverage_before_period_and_flush_across_midnight(self):
        t = self.midnight
        self.assertEqual(self.send(total=4, segments=json.dumps([
            [t - 3000, t - 1000, [1, 2]], [t - 1000, t + 500, [3]]])), 201)
        self.assertEqual(self.send(total=4, sequence=2, segments=json.dumps([
            [t, t + 700, [3]], [t + 700, t + 1200, [4]]])), 201)
        result = self.detailed()
        self.assertEqual((result["views"], result["unique_pages"], result["active_ms"]), (1, 2, 1200))
        self.assertEqual(result["completions"], 1)
        self.assertEqual(self.detailed(dates="from=2025-01-01&to=2025-01-02")["views"], 4)

    def test_disjoint_tags_and_rankings(self):
        book = self.session.query(db.Books).one()
        book.tags = [db.Tags("分類:同人誌"), db.Tags("其他:畫集")]
        book.languages = [db.Languages("jpn")]
        book.authors = [db.Authors("Demo", "Demo", "")]
        self.session.commit()
        self.assertEqual(self.send(), 201)
        result = self.detailed()
        self.assertEqual([x["name"] for x in result["types"]], ["同人畫集"])
        self.assertEqual(result["languages"][0]["name"], "日文")
        self.assertEqual(result["authors"][0]["name"], "Demo")
        self.assertEqual(len(result["tags"]), 2)

    def test_saved_page_views_require_current_account_and_revision(self):
        from cps import page_favorites
        book = self.session.query(db.Books).one()
        book.path = ""
        with self.client.application.test_request_context(headers={"X-Account": "1"}):
            revision = page_favorites.revision(book, "cbz")
        self.assertTrue(revision)
        saved = ub.PageFavorite(user_id=1, book_id=1, book_uuid=book.uuid, format="cbz",
                                page=1, name="01.jpg", revision=revision, digest="fixture")
        self.session.add(saved)
        self.session.commit()
        self.assertEqual(self.send(), 201)
        self.assertEqual(self.detailed()["favorites"][0]["views"], 1)
        self.assertEqual(self.detailed(2)["favorites"], [])
        saved.revision = "stale"
        self.session.commit()
        self.assertEqual(self.detailed()["favorites"], [])

    def test_pause_resume_does_not_replay_paused_intervals(self):
        user = ub.User()
        user.id, user.role = 1, 1
        user.view_settings = {"other": {"still": True}}
        self.session.add(user)
        self.session.commit()
        user.role_viewer = lambda: True
        with patch.object(web, "current_user", user):
            def save(**data):
                return self.client.post("/stats-settings", data=dict({"account": 1}, **data))
            self.assertEqual(save(account=2, enabled="0").status_code, 409)
            self.assertEqual(save(enabled="0", guided="0").status_code, 400)
            self.assertFalse(save(enabled="0").json["enabled"])
            self.assertEqual(self.send(), 410)
            self.assertTrue(save(guided="1").json["guided"])
            self.assertTrue(save(enabled="1").json["enabled"])
            self.assertEqual(self.send(), 410)
            self.assertTrue(user.view_settings["other"]["still"])
            self.assertEqual(self.session.query(ub.ReadingActivity).count(), 0)
