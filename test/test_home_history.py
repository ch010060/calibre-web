"""Exercise comic progress with the real Flask route and isolated SQLite."""
import json
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager
from sqlalchemy import create_engine, text
from sqlalchemy.orm import scoped_session, sessionmaker

import cps
from cps import home_history, ub

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import helper, web


class HomeHistoryTest(TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (ub.ComicHistory, ub.Bookmark, ub.ReadBook, ub.KoboReadingState,
                      ub.KoboBookmark, ub.KoboStatistics, ub.HomeSignal, ub.PersonalShelf):
            model.__table__.create(engine)
        self.session = scoped_session(sessionmaker(bind=engine))
        self.addCleanup(self.session.remove)
        app = Flask(__name__)
        login = LoginManager(app)

        @login.request_loader
        def user(req):
            uid = int(req.headers.get("X-Test-User"))
            return SimpleNamespace(id=uid, is_authenticated=True, is_anonymous=uid == 3,
                                   role_viewer=lambda: uid != 4)

        app.add_url_rule("/<int:book_id>/<book_format>", "web.set_bookmark",
                         web.set_bookmark, methods=["GET", "POST"])
        app.add_url_rule("/toggle/<int:book_id>", "web.toggle_read", web.toggle_read, methods=["POST"])
        self.client = app.test_client()
        book = SimpleNamespace(uuid="book-1", data=[SimpleNamespace(format="CBZ"), SimpleNamespace(format="CBR")])
        db = SimpleNamespace(get_filtered_book=lambda k, allow_show_archived=False: book if k == 1 else None,
                             get_book_read_archived=lambda k, column: (book, ub.ReadBook.STATUS_FINISHED))
        for obj, attr, value in ((ub, "session", self.session), (web, "calibre_db", db),
                                 (web, "config", SimpleNamespace(config_read_column=0)),
                                 (home_history, "_page_counts", lambda ids: {1: 24})):
            p = patch.object(obj, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.visible = {1: {"formats": ["cbz", "cbr"]}, 2: {"formats": ["cbz"]}}

    def submit(self, url="/1/CBZ", uid=1, **values):
        data = dict(visit=100, sequence=1, total=24, bookmark=0, finished=0)
        data.update(values)
        return self.client.post(url, data=data, headers={"X-Test-User": str(uid)}).status_code

    def rows(self, uid=1):
        return home_history.records(uid, self.visible)

    def checked(self, **changes):
        params = dict(bookmark=9, total=10, account=1, revision="v1", base="0:0", finished=1, seen="[10]")
        params.update(changes)
        with patch.object(helper, "config", SimpleNamespace(config_read_column=0)), \
                patch.object(web, "_comic_archive_path", return_value="fixture"), \
                patch.object(web, "archive_version", return_value=params["revision"]):
            return self.submit(**params)

    def test_end_requires_coverage_and_a_confirmed_endpoint_across_visits(self):
        ub.set_personal_membership(1, 1, "later", True)
        ub.set_personal_membership(1, 1, "favorite", True)
        self.session.commit()
        self.assertEqual(self.checked(), 201)
        self.assertEqual(self.checked(visit=101, base="100:1", seen="[1,2,3,4,5,6,6,10]"), 201)
        self.assertEqual(self.checked(visit=102, base="100:1", seen="[7,8,9]"), 409)
        self.assertEqual(self.checked(visit=103, base="101:1", seen="[10]"), 201)
        self.assertFalse(self.rows()[0]["finished"])
        # A full page count alone still does not prove the bottom was visible.
        self.assertEqual(self.checked(sequence=2, visit=103, finished=0, seen="[9]"), 201)
        self.assertFalse(self.rows()[0]["finished"])
        self.assertIsNotNone(self.session.query(ub.PersonalShelf).one().later_at)
        self.assertFalse(self.session.query(ub.ReadBook).count())
        # Exactly 8 distinct pages, including a final spread starting on page 9.
        self.assertEqual(self.checked(visit=104, base="103:2", bookmark=8, seen="[9,10]"), 201)
        self.assertTrue(self.rows()[0]["finished"])
        self.assertIsNone(self.session.query(ub.ComicHistory).one().coverage)
        self.assertEqual(self.session.query(ub.ReadBook).one().completed_via, "reader")
        self.assertIsNone(self.session.query(ub.PersonalShelf).one().later_at)
        self.assertIsNotNone(self.session.query(ub.PersonalShelf).one().favorite_at)

        ub.set_personal_membership(1, 1, "later", True)
        self.session.commit()
        self.assertEqual(self.checked(visit=104, base="103:2", bookmark=8, seen="[9,10]"), 201)
        self.assertEqual(self.checked(visit=104, sequence=2, bookmark=7, finished=0, seen="[8]"), 201)
        self.assertTrue(self.rows()[0]["finished"])
        self.assertIsNotNone(self.session.query(ub.PersonalShelf).one().later_at)
        self.assertEqual(self.checked(visit=105, base="104:2", bookmark=0, finished=0, seen="[1]"), 201)
        self.assertEqual(self.checked(visit=105, sequence=2), 201)
        self.assertEqual([r["finished"] for r in self.rows()], [False, True])
        self.assertIsNotNone(self.session.query(ub.PersonalShelf).one().later_at)

    def test_coverage_never_crosses_an_edition_or_an_account(self):
        for sequence, args in enumerate((dict(revision="v2"), dict(total=11, bookmark=10, seen="[11]")), 1):
            self.assertEqual(self.checked(sequence=sequence * 2 - 1, seen="[1,2,3,4,5,6,7]", finished=0), 201)
            self.assertEqual(self.checked(sequence=sequence * 2, **args), 201)
            self.assertFalse(self.rows()[0]["finished"])
        self.assertEqual(self.checked(sequence=5, seen="[1,2,3,4,5,6,7]", finished=0), 201)
        self.assertEqual(self.checked(uid=2, account=2), 201)
        self.assertEqual(self.checked(url="/1/CBR"), 201)
        web.calibre_db.get_filtered_book(1).uuid = "replaced"
        self.assertEqual(self.checked(sequence=6), 201)
        web.calibre_db.get_filtered_book(1).uuid = None
        self.assertEqual(self.checked(sequence=7, seen="[1,2,3,4,5,6,7,8,9,10]"), 201)
        self.assertFalse(self.session.query(ub.ReadBook).count())

    def test_manual_completion_invalidates_pending_coverage(self):
        self.assertEqual(self.checked(finished=0, seen="[1,2,3,4,5,6,7]"), 201)
        with patch.object(helper, "config", SimpleNamespace(config_read_column=0)):
            self.assertEqual(self.client.post("/toggle/1", headers={"X-Test-User": "1"},
                                              data={"read_status": "true"}).status_code, 200)
        self.assertTrue(self.rows()[0]["finished"])
        self.assertIsNone(self.session.query(ub.ComicHistory).one().coverage)
        self.assertEqual(self.checked(sequence=2), 409)
        self.assertEqual(self.session.query(ub.ReadBook).one().completed_via, "manual")

    def test_failed_commit_preserves_bookmark_coverage_and_later_for_retry(self):
        ub.set_personal_membership(1, 1, "later", True)
        self.session.commit()
        self.assertEqual(self.checked(bookmark=6, finished=0, seen="[1,2,3,4,5,6,7]"), 201)
        error = web.OperationalError("commit", {}, Exception("offline"))
        with patch.object(self.session, "commit", side_effect=error), patch.object(web.log, "exception"):
            self.assertEqual(self.checked(sequence=2), 503)
        self.assertEqual(self.session.query(ub.Bookmark).one().bookmark_key, "6")
        self.assertEqual(self.session.query(ub.ComicHistory).one().coverage["pages"], list(range(1, 8)))
        self.assertIsNotNone(self.session.query(ub.PersonalShelf).one().later_at)
        self.assertFalse(self.session.query(ub.ReadBook).count())
        self.assertEqual(self.checked(sequence=2), 201)
        self.assertTrue(self.rows()[0]["finished"])
        self.assertFalse(self.session.query(ub.PersonalShelf).count())

    def test_legacy_or_invalid_coverage_does_not_auto_finish(self):
        self.assertEqual(self.checked(seen=None), 201)
        self.assertFalse(self.rows()[0]["finished"])
        for invalid in ("true", "{}", "[true]", "[-1]", "[11]", "[1.0]", "[", json.dumps([1] * 4097)):
            self.assertEqual(self.checked(sequence=2, seen=invalid), 400)
        self.assertEqual(self.checked(sequence=2, seen="[1,2,3,4,5,6,7,8]"), 201)
        self.assertFalse(self.rows()[0]["finished"])
        self.assertEqual(self.checked(sequence=3, bookmark=1, seen="[10]"), 201)
        self.assertFalse(self.rows()[0]["finished"])
        self.assertEqual(self.submit(visit=101, bookmark=23), 201)
        self.assertFalse(self.rows()[0]["finished"])

    @patch.object(helper, "config", SimpleNamespace(config_read_column=0))
    @patch.object(web, "_comic_archive_path", return_value="fixture")
    @patch.object(web, "archive_version", return_value="v1")
    def test_checked_reader_requires_current_account_archive_and_position(self, *_):
        params = dict(account=1, revision="v1", base="0:0")
        self.assertEqual(self.submit(bookmark=7, **params), 201)
        self.assertEqual(self.submit(bookmark=7, **params), 201)  # Lost acknowledgement
        self.assertEqual(self.submit(visit=105, bookmark=23, **params), 409)
        self.assertFalse(self.session.query(ub.ReadBook).count())
        self.assertEqual(self.submit(uid=2, **params), 403)
        self.assertEqual(self.submit(**dict(params, revision="v2")), 412)
        response = self.client.get("/1/CBZ", query_string=params, headers={"X-Test-User": "1"})
        self.assertEqual(response.json["page"], 8)
        self.assertEqual(response.json["base"], "100:1")
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(self.submit(visit=106, bookmark=23, finished=1, seen=json.dumps(list(range(1, 25))),
                                     **dict(params, base="100:1")), 201)
        self.assertTrue(self.rows()[0]["finished"])
        self.assertEqual(self.session.query(ub.ReadBook).one().read_status, ub.ReadBook.STATUS_FINISHED)

    def test_stale_request_preserves_newer_position_and_bookmark(self):
        self.assertEqual(self.submit(sequence=3, bookmark=7), 201)
        self.assertEqual(self.submit(sequence=2, bookmark=18), 204)
        self.assertEqual(self.submit(visit=90, sequence=4, bookmark=12), 204)
        self.assertEqual(self.session.query(ub.Bookmark).one().bookmark_key, "7")
        self.assertEqual(self.rows()[0]["page"], 8)
        self.assertEqual(self.submit(visit=101, bookmark=2), 201)
        self.assertEqual([r["page"] for r in self.rows()], [3])

    def test_final_spread_and_revisit_then_reread(self):
        self.submit(bookmark=5)
        self.submit(sequence=2, bookmark=22, finished=1)
        completion = self.rows()[0]
        self.assertEqual(completion["page"], 24)
        self.assertTrue(completion["finished"])
        self.assertEqual(self.session.query(ub.Bookmark).one().bookmark_key, "22")
        self.submit(visit=101, bookmark=22, finished=1)
        self.assertEqual(self.rows(), [completion])
        self.submit(visit=102, bookmark=1)
        self.assertEqual(self.rows()[1:], [completion])
        self.assertFalse(self.rows()[0]["finished"])
        home_history.finish(1, 1)
        self.session.commit()
        self.assertTrue(all(r["finished"] for r in self.rows()))
        self.assertEqual(self.submit(visit=102, sequence=2, bookmark=2), 204)

    def test_access_and_account_boundaries(self):
        self.submit(bookmark=3)
        self.submit("/1/cbr", bookmark=6)
        self.assertEqual(self.rows(uid=2), [])
        self.assertEqual(self.submit(uid=2, bookmark=12), 201)
        self.assertEqual(self.rows(uid=2)[0]["page"], 13)
        self.assertEqual(len(self.rows()), 2)
        self.visible[1]["formats"] = ["cbz"]
        self.assertEqual([r["page"] for r in self.rows()], [4])
        self.visible.pop(1)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.submit("/2/CBZ"), 404)
        self.assertEqual(self.submit("/1/CBT"), 404)
        self.assertEqual(self.submit(uid=3), 403)
        self.assertEqual(self.submit(uid=4), 403)

    def test_reader_toggle_before_bookmark_and_manual_mark_read(self):
        headers = {"X-Test-User": "1"}
        self.submit(bookmark=2)
        with patch.object(helper, "config", SimpleNamespace(config_read_column=0)):
            response = self.client.post("/toggle/1?from_reader=1", headers=headers, data={"read_status": "true"})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(self.rows()[0]["finished"])
            self.assertEqual(self.submit(sequence=2, bookmark=22, finished=1), 201)
            self.assertEqual(self.session.query(ub.Bookmark).one().bookmark_key, "22")
            self.assertTrue(self.rows()[0]["finished"])
            self.submit(visit=101, bookmark=4)
            self.assertFalse(self.rows()[0]["finished"])
            self.assertEqual(self.client.post("/toggle/1", headers=headers, data={"read_status": "true"}).status_code, 200)
            self.assertTrue(self.rows()[0]["finished"])

    def test_table_editor_marks_in_progress_read_and_preserves_other_accounts(self):
        self.submit(bookmark=3)
        self.submit(uid=2, bookmark=1)
        with self.client.application.test_request_context(headers={"X-Test-User": "1"}), \
                patch.object(helper, "config", SimpleNamespace(config_read_column=0)):
            self.assertFalse(helper.edit_book_read_status(1, True))
        self.assertTrue(self.rows()[0]["finished"])
        self.assertFalse(self.rows(2)[0]["finished"])

    def test_configured_column_drives_legacy_completion_and_re_read(self):
        # Stand in for Calibre's dynamically mapped boolean column.
        column = SimpleNamespace(book=ub.HomeSignal.book_id, value=ub.HomeSignal.hidden)
        for book_id in (1, 2):
            self.session.add(ub.HomeSignal(book_id=book_id, user_id=1, hidden=True))
        self.session.add(ub.Bookmark(user_id=1, book_id=1, format="CBZ", bookmark_key="4"))
        self.session.commit()
        with patch.object(home_history, "config", SimpleNamespace(config_read_column=7)), \
                patch.object(home_history, "calibre_db", SimpleNamespace(session=self.session)), \
                patch.dict(home_history.db.cc_classes, {7: column}):
            self.assertEqual({r["book_id"] for r in self.rows() if r["finished"]}, {1, 2})
            self.assertEqual(self.submit(bookmark=2), 201)
            self.assertEqual([(r["page"], r["finished"]) for r in self.rows() if r["book_id"] == 1],
                             [(3, False), (24, True)])

    def test_legacy_finished_without_bookmark_and_unknown_totals(self):
        self.session.execute(ub.ReadBook.__table__.insert().values(user_id=1, book_id=1, read_status=1))
        self.session.add(ub.Bookmark(user_id=1, book_id=2, format="CBZ", bookmark_key="6"))
        self.session.commit()
        rows = self.rows()
        self.assertEqual([(r["page"], r["total"], r["when"]) for r in rows],
                         [(7, None, None), (24, 24, None)])
        self.submit(bookmark=2)
        self.assertEqual([r["page"] for r in self.rows() if r["book_id"] == 1], [3, 24])
        self.assertIsNone(self.rows()[1]["when"])

    def test_local_completion_date_is_per_user_and_survives_first_reread(self):
        self.session.add(ub.Bookmark(user_id=1, book_id=2, format="CBZ", bookmark_key="4"))
        self.session.commit()
        with self.client.application.test_request_context(headers={"X-Test-User": "1"}), \
                patch.object(helper, "config", SimpleNamespace(config_read_column=0)):
            self.assertFalse(helper.edit_book_read_status(1, True))
            first = self.rows()[0]["when"]
            self.assertIsNotNone(first)
            self.assertFalse(helper.edit_book_read_status(2, True))
            self.assertFalse(helper.edit_book_read_status(1, True))
            self.assertEqual([row["book_id"] for row in self.rows()], [2, 1])
            self.assertEqual(self.rows()[1]["when"], first)
            self.assertEqual(self.rows(2), [])
            self.assertFalse(helper.edit_book_read_status(2, False))
            self.assertIsNone(self.session.query(ub.ReadBook).filter_by(book_id=2).one().completed_at)
            self.assertFalse(helper.edit_book_read_status(2, True))
            self.assertGreater(self.rows()[0]["when"], first)
        self.assertEqual(self.submit(visit=home_history.new_visit(), bookmark=2), 201)
        prior = [row for row in self.rows() if row["book_id"] == 1 and row["finished"]]
        self.assertEqual([row["when"] for row in prior], [first])

    def test_reader_toggle_before_first_bookmark_does_not_invent_a_reread(self):
        visit = home_history.new_visit()
        with patch.object(helper, "config", SimpleNamespace(config_read_column=0)):
            response = self.client.post("/toggle/1?from_reader=1", headers={"X-Test-User": "1"},
                                        data={"read_status": "true"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.submit(visit=visit, bookmark=2), 201)
        self.assertEqual(self.submit(visit=visit, sequence=2, bookmark=23, finished=1), 201)
        self.assertEqual([row["finished"] for row in self.rows()], [True])

    def test_legacy_schema_migration_is_idempotent_without_estimated_dates(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE comic_history (finished BOOLEAN)"))
            conn.execute(text("INSERT INTO comic_history VALUES (1), (0)"))
            conn.execute(text("CREATE TABLE reading_activity (segments JSON)"))
            conn.execute(text("INSERT INTO reading_activity VALUES ('[[1,501,[1]]]')"))
            conn.execute(text("CREATE TABLE book_read_link (id INTEGER PRIMARY KEY, book_id INTEGER, "
                              "user_id INTEGER, read_status INTEGER, last_modified DATETIME, "
                              "last_time_started_reading DATETIME, times_started_reading INTEGER)"))
            conn.execute(text("INSERT INTO book_read_link VALUES (1, 1, 1, 1, '2020-01-01 00:00:00', NULL, 0)"))
        session = sessionmaker(bind=engine)()
        self.addCleanup(session.close)
        for _ in range(2):
            ub.migrate_readBook(engine, session)
            self.assertEqual(session.execute(text("SELECT segments, partial_ends FROM reading_activity")).fetchall(),
                             [('[[1,501,[1]]]', None)])
            self.assertEqual(session.execute(text("SELECT finished, coverage FROM comic_history")).fetchall(),
                             [(1, None), (0, None)])
            book = session.query(ub.ReadBook).one()
            self.assertIsNone(book.completed_at)
            self.assertEqual(book.read_status, ub.ReadBook.STATUS_FINISHED)
            self.assertEqual(book.last_modified.year, 2020)

    def test_stale_device_or_kobo_update_does_not_move_finish_date(self):
        self.session.add(ub.ReadBook(user_id=1, book_id=1, read_status=ub.ReadBook.STATUS_IN_PROGRESS))
        self.session.commit()
        other = sessionmaker(bind=self.session.bind)()
        self.addCleanup(other.close)
        stale = other.query(ub.ReadBook).one()
        self.session.query(ub.ReadBook).one().read_status = ub.ReadBook.STATUS_FINISHED
        self.session.commit()
        first = self.rows()[0]["when"]
        self.assertIsNotNone(first)
        stale.read_status = ub.ReadBook.STATUS_FINISHED
        other.commit()
        stale.times_started_reading += 1
        other.commit()
        self.assertEqual(stale.completed_at, first)
        stale.read_status = ub.ReadBook.STATUS_IN_PROGRESS
        other.commit()
        self.assertIsNone(stale.completed_at)

    def test_repeated_finish_of_legacy_book_keeps_unknown_date(self):
        self.session.execute(ub.ReadBook.__table__.insert().values(user_id=1, book_id=1, read_status=1))
        self.session.commit()
        with self.client.application.test_request_context(headers={"X-Test-User": "1"}), \
                patch.object(helper, "config", SimpleNamespace(config_read_column=0)):
            self.assertFalse(helper.edit_book_read_status(1, True))
        self.assertIsNone(self.rows()[0]["when"])

    def test_invalid_payload_leaves_progress_intact_and_epub_is_unchanged(self):
        self.submit(bookmark=3)
        for values in (dict(total=0), dict(bookmark=24), dict(bookmark=-1), dict(sequence=0),
                       dict(visit="bad"), dict(visit=10**30), dict(finished="bad")):
            self.assertEqual(self.submit(**values), 400)
        self.assertEqual(self.session.query(ub.Bookmark).one().bookmark_key, "3")
        self.assertEqual(self.client.post("/1/EPUB", data={"bookmark": "epubcfi(/2)"},
                                          headers={"X-Test-User": "1"}).status_code, 201)
        self.assertEqual([r["page"] for r in self.rows()], [4])
