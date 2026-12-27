"""The scheduled worker and standalone tag runner share only a bounded, private journal."""
from pathlib import Path
from datetime import datetime
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import maintenance_events as events


class EventTest(TestCase):
    def test_schedule_has_grace_and_does_not_invent_legacy_history(self):
        now = datetime(2026, 12, 27, 6)
        prior = [{"started": "2026-12-26T05:30:01", "state": "ok"}]
        self.assertEqual(events.schedule_status([], 5, 30, now), "unverified")
        self.assertEqual(events.schedule_status(prior, 5, 30, now.replace(minute=34, hour=5)), "pending")
        self.assertEqual(events.schedule_status(prior, 5, 30, now), "overdue")
        today = [{"started": "2026-12-27T05:31:00", "state": "deferred"}]
        self.assertEqual(events.schedule_status(today, 5, 30, now), "deferred")

    def test_daily_soft_error_and_empty_run(self):
        from cps.tasks import maintenance_history
        for error in (True, False):
            journal = events.Journal(self.app, "a", "daily")
            report = dict(time=datetime.now().strftime("%F %T"), errors=[], rows=0,
                          backup_status="verified_unchanged")
            run = maintenance_history.Run(self.app, "a", report, journal)
            run.begin("creator_discovery")
            report["creator_discovery"] = {"sources": {"error": "OSError"} if error else {"checked": 0},
                                           "durations": {"sources": 2.5}}
            run.finish()
        rows = events.recent(self.app, "a", "daily")
        self.assertEqual([row["state"] for row in rows], ["unchanged", "partial"])
        self.assertEqual(rows[0]["steps"][-1]["parts"]["sources"]["duration"], 2.5)
        self.assertEqual(rows[1]["reason"], "creator_discovery")

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Path(directory.name) / "app.db"
        self.app.touch()

    def test_same_day_failure_is_not_erased_and_libraries_are_isolated(self):
        for state in ("failed", "unchanged"):
            run = events.Journal(self.app, "a", "daily")
            run.begin("search")
            run.finish(state, {"uploaded": 0, "book": "private/title"})
        events.Journal(self.app, "b", "daily").finish("ok", {})
        rows = events.recent(self.app, "a", "daily")
        self.assertEqual([r["state"] for r in rows], ["unchanged", "failed"])
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        self.assertNotIn("private", str(rows))
        self.assertEqual(rows[1]["steps"][0]["state"], "failed")
        self.assertEqual(events.recent(self.app, "a", "tags"), [])
        self.assertEqual(self.app.stat().st_size, 0)

    def test_interrupted_job_keeps_completed_phases(self):
        job = events.Journal(self.app, "a", "tags")
        job.begin("wait_lock")
        job.begin("inference")
        with patch.object(events, "_alive", return_value=False):
            record = events.recent(self.app, "a", "tags")[0]
        self.assertEqual(record["state"], "interrupted")
        self.assertEqual([s["state"] for s in record["steps"]], ["ok", "interrupted"])

    def test_noop_cooldown_pause_and_nested_failures(self):
        self.assertEqual(events.outcome({"checked": 0, "cooldown": 36}), "cooldown")
        self.assertEqual(events.outcome({"sources": {"paused": "reading"}}), "deferred")
        self.assertEqual(events.outcome({"sources": {"error": "OSError"}}), "partial")
        self.assertEqual(events.outcome({"failed": 1, "written": 2}), "partial")
        self.assertEqual(events.outcome({"written": 0, "unchanged": 1800}), "unchanged")
        self.assertEqual(events.outcome({"issues": 1}), "partial")

    def test_bad_history_does_not_block_work(self):
        (self.app.parent / ".app.db.maintenance.db").mkdir()
        with self.assertLogs(events.__name__, level="WARNING"):
            job = events.Journal(self.app, "a", "daily")
            job.begin("database")
            job.finish("ok", {})
        self.assertEqual(events.recent(self.app, "a", "daily"), [])

    def test_phase_spike_and_repeated_work(self):
        prior = [dict(steps=[dict(name="pages", duration=17)], state="ok")] * 7
        row = dict(steps=[dict(name="pages", duration=70.9)], counts={"repeated": 2})
        self.assertIn("slow_pages", events.alerts(row, prior))
        self.assertIn("repeated", events.alerts(row, prior))
        self.assertEqual(events.alerts(dict(steps=[], counts={"covers": 7323, "library": 3117}), prior),
                         ["spike_covers"])
        repairs = [dict(steps=[], counts={"repaired": 1}, state="ok")] * 3
        self.assertEqual(events.alerts(repairs[0], repairs[1:]), ["recurrent_vector_repair"])
        self.assertNotIn("slow_pages", events.alerts(row, prior[:2]))
        self.assertEqual(events.alerts(dict(steps=[], counts={"uploaded": 4}), prior), [])
