"""The local master switch registers one complete, ordered maintenance run."""
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from pathlib import Path

import cps
from jinja2 import Environment, FileSystemLoader

with NamedTemporaryFile() as gd, patch.object(cps.cli_param, "gd_path", gd.name, create=True):
    from cps import schedule
    from cps.tasks import daily_maintenance as daily
    from cps.services.worker import STAT_FINISH_SUCCESS, STAT_ENDED


class DailySnapshotTest(TestCase):
    def setUp(self):
        self.config = SimpleNamespace(config_use_google_drive=False, schedule_auto_maintenance=True,
                                      schedule_generate_book_covers=True, config_content_thumbs_enabled=True,
                                      schedule_generate_series_covers=False, schedule_meilisearch_sync=True,
                                      config_meilisearch_enabled=False, config_calibre_dir="library",
                                      config_calibre_uuid="uuid", schedule_daily_paused=False)
        self.order = []
        for setting in (patch.object(schedule, "config", self.config), patch.object(daily.ub, "app_DB_path", "app"),
                        patch.object(daily, "Path"), patch.object(daily.dbm, "_catalog_stamp", return_value=1),
                        patch.object(daily.dbm, "maintain", side_effect=self.backup),
                        patch.object(daily, "maintain_cache", side_effect=self.cache),
                        patch.object(daily.thumbnail_coverage, "scan", side_effect=self.coverage),
                        patch.object(daily.snapshots, "prune", side_effect=self.prune),
                        patch.object(daily, "TaskGenerateCoverThumbnails", side_effect=lambda: self.child("covers")),
                        patch.object(daily, "TaskGenerateContentThumbnails", side_effect=lambda: self.child("pages"))):
            setting.start()
            self.addCleanup(setting.stop)
        self.task = schedule.get_scheduled_tasks(False)[0][0]()

    def backup(self, *args):
        self.order.append("backup")
        return {"rows": 0}, None

    def cache(self, *args, **kwargs):
        self.order.append("cache")
        return {"unknown": 0}, None

    def coverage(self, *args, scheduled, guard):
        self.assertTrue(scheduled)
        guard()
        self.order.append("coverage")
        return dict.fromkeys(daily.thumbnail_coverage.FIELDS, 0), {}, None

    def prune(self, *args):
        self.order.append("prune")
        return {"removed": 2, "bytes": 123}

    def child(self, name):
        def run(worker):
            self.order.append(name)
            if worker == "stop":
                self.assertTrue(self.task.is_cancellable)
                self.task.stat = STAT_ENDED
                self.assertEqual(child.stat, STAT_ENDED)
        child = Mock(stat=STAT_FINISH_SUCCESS, generated=3, failed=0, skipped=0, start=run)
        return child

    def test_interactive_endpoints_signal_without_database_heartbeats(self):
        from flask import Flask
        from cps import web
        app = Flask(__name__)
        app.before_request(web.prioritize_interactive_requests)
        app.add_url_rule('/<data>/stored/1/2', 'web.books_list', lambda data: data)
        app.add_url_rule('/reader', 'web.get_comic_book', lambda: 'page')
        app.add_url_rule('/suggest', 'search.suggest', lambda: 'suggest')
        client = app.test_client()
        with patch.object(web, 'current_user', SimpleNamespace(is_authenticated=True)), \
                patch.object(daily.intake_status, '_activity', {}) as activity:
            for url, expected in (('/search/stored/1/2', 'search'), ('/advsearch/stored/1/2', 'search'),
                                  ('/suggest', 'search'), ('/reader', 'reading'), ('/new/stored/1/2', None)):
                activity.clear()
                self.assertEqual(client.get(url).status_code, 200)
                self.assertEqual(daily.intake_status.foreground(), expected)

    def test_search_outage_still_allows_local_registration(self):
        from cps import creator_directory
        self.config.config_meilisearch_enabled = True
        self.config.config_meilisearch_host = "http://example.invalid"
        with NamedTemporaryFile() as state, \
                patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar', side_effect=lambda name:
                             Path(state.name) if name == 'discovery' else Path(state.name + '.absent')), \
                patch.object(daily.meili_sync, 'reconcile', side_effect=OSError()), \
                patch('scripts.creator_maintenance.run_daily', return_value={'registration': {'books': 1}}) as job:
            self.task.start(None)
            self.assertEqual(self.task.latest['errors'], ['search/offline'])
            job.assert_called_once()
            self.assertEqual(self.task.latest['creator_discovery']['registration']['books'], 1)
            self.assertNotIn('retired', self.task.latest)

    def test_discovery_opt_in_and_catalog_guard(self):
        from cps import creator_directory

        def changed(*args, guard, pause):
            self.config.schedule_auto_maintenance = False
            guard()

        with NamedTemporaryFile() as state, \
                patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar', side_effect=lambda name:
                             Path(state.name) if name == 'discovery' else Path(state.name + '.absent')), \
                patch('scripts.creator_maintenance.run_daily', side_effect=changed) as job:
            self.task.start(None)
            job.assert_called_once()
            self.assertIn('creator_discovery/changed', self.task.latest['errors'])

    def test_timed_pause_protects_backup_and_leaves_manual_requests_pending(self):
        from cps import creator_directory
        with NamedTemporaryFile() as file, \
                patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar', return_value=Path(file.name)), \
                patch.object(daily.maintenance_events, 'pause_reason', return_value="paused"), \
                patch('scripts.creator_maintenance.artwork_requests', return_value=('a1',)) as requests, \
                patch('scripts.creator_maintenance.run_daily') as discover, \
                patch('scripts.creator_pixiv.refresh_creator_pixiv') as pixiv, \
                patch('scripts.creator_banners.build_creator_banners') as banners, \
                patch('scripts.creator_backdrops.build_creator_backdrops') as backdrops:
            self.task.start(None)
            for job in (discover, pixiv, banners, backdrops):
                job.assert_not_called()
            self.assertFalse(any("completed" in call.kwargs for call in requests.call_args_list))
            self.assertIn("backup", self.order)
            self.assertIn("coverage", self.order)
            self.assertEqual(self.task.latest["state"], "deferred")
            self.assertEqual(self.task.latest["creator_paused"], "paused")

    def test_pause_during_discovery_leaves_art_pending_and_preserves_first_result(self):
        from cps import creator_directory

        def scan(*args, guard, pause):
            self.assertIsNone(pause())
            admin.return_value = "paused"
            self.assertEqual(pause(), "paused")
            return {"discovery": {"checked": 1, "paused": "paused"}}

        with NamedTemporaryFile() as file, \
                patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar', return_value=Path(file.name)), \
                patch.object(daily.maintenance_events, 'pause_reason', return_value=None) as admin, \
                patch('scripts.creator_maintenance.artwork_requests', return_value=('a1',)) as requests, \
                patch('scripts.creator_maintenance.run_daily', side_effect=scan), \
                patch('scripts.creator_pixiv.refresh_creator_pixiv', return_value={}), \
                patch('scripts.creator_banners.build_creator_banners') as banners:
            self.task.start(None)
            banners.assert_not_called()
            requests.assert_called_once_with(Path(file.name))
            self.assertEqual(self.task.latest["state"], "deferred")
            self.assertEqual(self.task.latest["creator_discovery"]["discovery"]["checked"], 1)

    def test_busy_foreground_keeps_art_requests_pending(self):
        from cps import creator_directory
        with NamedTemporaryFile() as file, \
                patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar', return_value=Path(file.name)), \
                patch.object(daily.intake_status, 'foreground', return_value='search'), \
                patch('scripts.creator_maintenance.artwork_requests', return_value=('a1',)) as requests, \
                patch('scripts.creator_maintenance.run_daily', return_value={}) as discover, \
                patch('scripts.creator_pixiv.refresh_creator_pixiv') as pixiv, \
                patch('scripts.creator_banners.build_creator_banners') as banners, \
                patch('scripts.creator_backdrops.build_creator_backdrops') as backdrops:
            self.task.start(None)
            discover.assert_called_once()
            requests.assert_called_once_with(Path(file.name))
            for job in (pixiv, banners, backdrops):
                job.assert_not_called()
            self.assertEqual(self.task.latest['creator_paused'], 'search')

    def test_pause_mid_artwork_keeps_request_and_completed_banner(self):
        from cps import creator_directory
        from scripts import creator_maintenance as jobs

        def render(*args, guard, **kwargs):
            guard()
            admin.return_value = "paused"
            guard()
            self.fail("continued after pause")

        for stage in ("banners", "backdrops"):
            with self.subTest(stage=stage), NamedTemporaryFile() as file, \
                    patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                    patch.object(creator_directory, 'sidecar', return_value=Path(file.name)), \
                    patch.object(daily.intake_status, 'foreground', return_value=None), \
                    patch.object(daily.maintenance_events, 'pause_reason', return_value=None) as admin, \
                    patch('scripts.creator_maintenance.run_daily', return_value={}), \
                    patch('scripts.creator_pixiv.refresh_creator_pixiv', return_value={}), \
                    patch('scripts.creator_banners.build_creator_banners', return_value={'written': 1}) as banners, \
                    patch('scripts.creator_backdrops.build_creator_backdrops', return_value={'written': 1}) as bg:
                state = Path(file.name)
                jobs.enqueue(state, "a1")
                target = banners if stage == "banners" else bg
                target.side_effect = render
                task = schedule.get_scheduled_tasks(False)[0][0]()
                task.start(None)
                self.assertEqual(task.latest["state"], "deferred")
                self.assertEqual(task.latest["phase_states"]["creator_" + stage], "deferred")
                self.assertEqual(jobs.artwork_requests(state), ("a1",))
                if stage == "banners":
                    bg.assert_not_called()
                target.side_effect = None
                admin.return_value = None
                schedule.get_scheduled_tasks(False)[0][0]().start(None)
                self.assertEqual(banners.call_args.kwargs["regenerate"], ("a1",) if stage == "banners" else ())
                self.assertEqual(bg.call_args.kwargs["regenerate"], ("a1",))
                self.assertEqual(jobs.artwork_requests(state), ())

    def test_manual_artwork_pair_is_scheduled_together(self):
        from cps import creator_directory
        with NamedTemporaryFile() as file, \
                patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar', return_value=Path(file.name)), \
                patch.object(daily.intake_status, '_activity', {}), \
                patch('scripts.creator_maintenance.artwork_requests', return_value=('a1',)) as requests, \
                patch('scripts.creator_maintenance.run_daily', return_value={}), \
                patch('scripts.creator_pixiv.refresh_creator_pixiv'), \
                patch('scripts.creator_banners.build_creator_banners',
                      side_effect=lambda *a, **kw: daily.intake_status.note_activity('search') or {'written': 1}), \
                patch('scripts.creator_backdrops.build_creator_backdrops', return_value={'written': 1}) as bg:
            self.task.start(None)
            bg.assert_called_once()
            requests.assert_called_with(Path(file.name), completed=('a1',))

    def test_banner_job_opt_in(self):
        from cps import creator_directory
        with patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar') as sidecar, \
                patch('scripts.creator_pixiv.refresh_creator_pixiv', return_value={'written': 1}) as refresh, \
                patch('scripts.creator_banners.build_creator_banners', return_value={'written': 0}) as build, \
                patch('scripts.creator_backdrops.build_creator_backdrops', return_value={'written': 0}) as backgrounds:
            sidecar.return_value.is_file.return_value = True
            jobs = Mock()
            jobs.attach_mock(refresh, 'pixiv')
            jobs.attach_mock(build, 'banners')
            jobs.attach_mock(backgrounds, 'backdrops')
            self.task.start(None)
            self.assertEqual([call[0] for call in jobs.mock_calls], ['pixiv', 'banners', 'backdrops'])
            self.assertEqual(self.task.latest['creator_pixiv'], {'written': 1})
            build.assert_called_once()
            self.assertEqual(self.task.stat, STAT_FINISH_SUCCESS)
            self.assertEqual(self.task.latest['creator_banners'], 0)
            backgrounds.assert_called_once()
            self.assertEqual(self.task.latest['creator_backdrops'], 0)

    def test_no_backdrop_installation_does_not_start_generation(self):
        from cps import creator_directory
        with patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar') as sidecar, \
                patch('scripts.creator_pixiv.refresh_creator_pixiv') as refresh, \
                patch('scripts.creator_backdrops.build_creator_backdrops') as build:
            sidecar.return_value.is_file.return_value = False
            self.task.start(None)
            refresh.assert_not_called()
            build.assert_not_called()
            self.assertNotIn('creator_backdrops', self.task.latest)

    def test_optional_lookup_failure_keeps_local_media_and_change_history(self):
        from cps import creator_directory
        with patch.object(creator_directory.cli_param, 'settings_path', 'app', create=True), \
                patch.object(creator_directory, 'sidecar') as sidecar, \
                patch('scripts.creator_pixiv.refresh_creator_pixiv', side_effect=OSError('private detail')), \
                patch('scripts.creator_banners.build_creator_banners', return_value={'written': 1}) as build, \
                patch('scripts.creator_backdrops.build_creator_backdrops', return_value={'written': 1}) as art, \
                patch.object(daily.catalog_changes, 'record') as record:
            sidecar.return_value.is_file.return_value = True
            self.task.start(None)
            self.assertEqual(self.task.latest['creator_pixiv'], {'error': 'OSError'})
            build.assert_called_once()
            art.assert_called_once()
            record.assert_called_once()
            self.assertEqual(self.task.stat, STAT_FINISH_SUCCESS)

    def test_auth_cleanup_runs_after_backup(self):
        from cps import access, passkeys
        with patch.object(passkeys, "prune") as keys, patch.object(access, "prune") as devices:
            self.task.start(None)
            self.assertEqual(self.order[0], "backup")
            keys.assert_called_once_with("app")
            devices.assert_called_once_with("app")

    def test_single_switch(self):
        self.assertEqual(len(schedule.get_scheduled_tasks(False)), 1)
        self.task.start(None)
        self.assertEqual(self.order, ["backup", "cache", "covers", "pages", "coverage", "prune"])
        self.assertEqual(self.task.stat, STAT_FINISH_SUCCESS)
        self.assertEqual(self.task.latest["retired"], 2)
        self.config.schedule_auto_maintenance = False
        self.config.schedule_daily_paused = True
        self.assertFalse(schedule.get_scheduled_tasks(False))

    def test_daily_vector_results_survive_partial_failure(self):
        self.config.config_meilisearch_enabled = True
        self.config.config_meilisearch_host = "http://example.invalid"
        for state in ("ok", "missing", "unavailable", "disabled"):
            with self.subTest(state=state):
                self.order.clear()
                result = dict(removed=0, unknown=0, uploaded=0, library=11, vector_status=state,
                              embedded=11 if state == "ok" else 6, vector_missing=0 if state == "ok" else 5,
                              repaired=5 if state == "ok" else 0, aliases_changed=0, aliases_updated=4)
                task = schedule.get_scheduled_tasks(False)[0][0]()
                with patch.object(daily.meili_sync, "reconcile", side_effect=[({}, "plan"), (result, None)]) as sync:
                    task.start(None)
                sync.assert_called_with("sync", approved="plan")
                self.assertIn("cache", self.order)
                for key in ("vector_status", "library", "embedded", "vector_missing", "repaired",
                            "aliases_changed", "aliases_updated"):
                    self.assertEqual(task.latest[key], result[key])
                if state in ("missing", "unavailable"):
                    self.assertEqual(task.state, "partial")
                    self.assertEqual(task.latest["errors"], ["search/vectors"])
                    self.assertNotIn("prune", self.order)
                else:
                    self.assertEqual(task.state, "done")
                    self.assertIn("prune", self.order)

    def test_daily_warms_search_after_maintenance_even_without_index_changes(self):
        self.config.config_meilisearch_enabled = True
        self.config.config_meilisearch_host = "http://example.invalid"
        self.config.ai_search_enabled = True
        result = dict(removed=0, unknown=0, uploaded=0, aliases_updated=0, repaired=0, vector_status="ok")
        with patch.object(daily.meili_sync, "reconcile", side_effect=[({}, "plan"), (result, None)]), \
                patch.object(daily.search_warmup, "warm_async", side_effect=lambda: self.order.append("warm")):
            self.task.start(None)
        self.assertEqual(self.task.state, "done")
        self.assertEqual(self.order, ["backup", "cache", "covers", "pages", "coverage", "prune", "warm"])

    def test_alias_errors_do_not_stop_other_maintenance(self):
        self.config.config_meilisearch_enabled = True
        self.config.config_meilisearch_host = "http://example.invalid"
        for reason in ("alias_offline", "alias_pending", "alias_verify"):
            with self.subTest(reason=reason):
                self.order.clear()
                task = schedule.get_scheduled_tasks(False)[0][0]()
                with patch.object(daily.meili_sync, "reconcile", side_effect=[
                        ({"aliases_changed": 2}, "plan"), daily.dbm.MaintenanceError(reason)]):
                    task.start(None)
                self.assertEqual(task.state, "partial")
                self.assertEqual(task.latest["errors"], ["search/" + reason])
                self.assertNotIn("aliases_updated", task.latest)
                self.assertEqual(self.order, ["backup", "cache", "covers", "pages", "coverage"])

    def test_cancel_and_failure_preserve_history(self):
        self.task.start("stop")
        self.assertEqual(self.order, ["backup", "cache", "covers"])
        self.assertEqual(self.task.stat, STAT_ENDED)
        with patch.object(daily, "TaskGenerateCoverThumbnails", return_value=Mock(stat=0)):
            self.task = schedule.get_scheduled_tasks(False)[0][0]()
            self.task.start(None)
            self.assertTrue(self.task.latest["errors"])
            self.assertNotIn("prune", self.order)

    def test_verification_results_and_failed_guard(self):
        for failure in ("missing", "changed", "failed", "disabled"):
            with self.subTest(failure=failure):
                self.order.clear()
                self.config.config_content_thumbs_enabled = failure != "disabled"
                task = schedule.get_scheduled_tasks(False)[0][0]()
                counts = dict.fromkeys(daily.thumbnail_coverage.FIELDS, 0)
                counts.update(pages=1000, missing_pages=1)
                error = {"changed": daily.dbm.MaintenanceError("changed"), "failed": OSError()}.get(failure)
                with patch.object(daily.thumbnail_coverage, "scan", side_effect=error,
                                  return_value=(counts, {}, None)):
                    task.start(None)
                if failure == "disabled":
                    self.assertEqual(task.state, "done")
                    self.assertIn("prune", self.order)
                else:
                    self.assertEqual(task.state, "partial")
                    self.assertEqual(task.latest["errors"], ["coverage/" + failure])
                    self.assertNotIn("prune", self.order)
                if error:
                    self.assertNotIn("coverage", task.latest)

    def test_one_checkbox(self):
        env = Environment(loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "cps/templates"))
        form = env.from_string(env.loader.get_source(env, "schedule_edit.html")[0].split("{% block body %}")[1]
                               .split("{% endblock %}")[0])
        html = form.render(config=self.config, g={"user": {"locale": "zh_Hant_TW"}}, title="test",
                           csrf_token=str, url_for=str, _=str)
        self.assertEqual(html.count('type="checkbox"'), 1)
        self.assertIn("整組", html)
