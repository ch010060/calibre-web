"""Dashboard data is independent of account backups and of the live catalog."""
from datetime import date, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import cps

with NamedTemporaryFile() as gd, patch.object(cps.cli_param, "gd_path", gd.name, create=True):
    from cps.tasks import daily_maintenance as daily, maintenance_history as history
    from cps.services.worker import STAT_FINISH_SUCCESS


class MaintenanceHistoryTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Path(folder.name) / "app.db"
        self.app.touch()
        self.config = SimpleNamespace(config_calibre_uuid="one", config_calibre_dir=folder.name,
                                      schedule_auto_maintenance=True, config_use_google_drive=False,
                                      schedule_meilisearch_sync=False, schedule_generate_book_covers=False,
                                      config_content_thumbs_enabled=False, schedule_generate_series_covers=False)
        for setting in (patch.object(daily.ub, "app_DB_path", self.app),
                        patch.object(daily.DailyMaintenance, "latest", None),
                        patch.object(history, "_latest", None)):
            setting.start()
            self.addCleanup(setting.stop)

    def begin(self, ago=0, library="one"):
        day = date.today() - timedelta(days=ago)
        return history.Run(self.app, library, dict(time=day.isoformat() + " 04:00:00", errors=[]))

    def test_no_history_until_run_then_last_per_library_per_day(self):
        self.assertEqual(daily.dashboard_history(self.config), [])
        self.assertFalse(history._file(self.app).exists())
        for ago in (32, 30, 29, 3, 0):
            self.begin(ago).finish()
        self.begin(library="two").finish()
        last = self.begin()
        last.report["errors"].append("search/offline")
        last.finish()
        history._latest = None
        rows = daily.dashboard_history(self.config)
        self.assertEqual([row["time"][:10] for row in rows],
                         [(date.today() - timedelta(days=d)).isoformat() for d in (29, 3, 0)])
        self.assertEqual(rows[-1]["errors"], ["search/offline"])
        self.assertEqual(history.history(self.app, "two")[0]["errors"], [])
        self.assertEqual(self.app.stat().st_size, 0)

    def test_running_and_finished_steps_and_interruption(self):
        with patch.object(history, "monotonic", side_effect=[10, 10, 15, 16, 18]):
            run = self.begin()
            run.begin("cache")
            active = daily.dashboard_history(self.config)[0]
            self.assertTrue(active["running"])
            self.assertEqual(active["steps"][-1]["duration"], 1)
            run.finish()
        history._latest = None
        done = daily.dashboard_history(self.config)[0]
        self.assertFalse(done["running"])
        self.assertEqual(done["duration"], 8)
        self.assertEqual(done["steps"], [dict(name="database", start=0, duration=5),
                                         dict(name="cache", start=5, duration=3)])
        self.begin()
        history._latest = None
        self.assertEqual(daily.dashboard_history(self.config)[0]["errors"], ["interrupted"])

    def test_history_failure_does_not_change_job_result(self):
        (self.app.parent / "metadata.db").touch()
        history._file(self.app).mkdir()
        task = daily.DailyMaintenance(self.config)
        with patch.object(daily.dbm, "_catalog_stamp", return_value=1), \
                patch.object(daily.dbm, "maintain", return_value=({"rows": 0}, None)), \
                patch.object(daily, "maintain_cache", return_value=({"unknown": 0}, None)), \
                patch.object(daily.thumbnail_coverage, "scan", return_value=(
                    dict.fromkeys(daily.thumbnail_coverage.FIELDS, 0), {}, None)), \
                patch.object(daily.snapshots, "prune", return_value={"removed": 0}), \
                self.assertLogs(history.__name__, level="WARNING"):
            task.start(None)
        self.assertEqual(task.stat, STAT_FINISH_SUCCESS)
        self.assertNotIn("steps", task.latest)
        row = daily.dashboard_history(self.config)[0]
        self.assertEqual([step["name"] for step in row["steps"]], ["database", "cache", "coverage", "retention"])
        self.assertEqual(row["errors"], [])

    def test_worker_exit_is_not_published_as_success(self):
        (self.app.parent / "metadata.db").touch()
        task = daily.DailyMaintenance(self.config)
        with patch.object(daily.dbm, "_catalog_stamp", return_value=1), \
                patch.object(daily.dbm, "maintain", side_effect=SystemExit), self.assertRaises(SystemExit):
            task.start(None)
        history._latest = None
        self.assertEqual(daily.dashboard_history(self.config)[0]["errors"], ["interrupted"])
