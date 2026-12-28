"""Both maintenance jobs share one fenced, read-only-input discovery pipeline."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import cps
from cps import config, constants, db, ub
from cps.tasks import gallery_discovery as gallery
from scripts import intake_status
from scripts.discovery_cache import scope_key
import test_discovery_input as fixture


class GalleryRefreshTest(TestCase):
    def setUp(self):
        data = fixture.DiscoveryInputTest()
        data.setUp()
        self.addCleanup(data.doCleanups)
        library, app, directory, _ = data.files
        self.app = app
        self.engine = create_engine('sqlite:///' + str(app))
        self.addCleanup(self.engine.dispose)
        ub.Base.metadata.create_all(self.engine)
        self.add_reader(1)
        with closing(sqlite3.connect(library)) as cx:
            cx.executescript("CREATE TABLE library_id(uuid); INSERT INTO library_id VALUES ('demo');")
        with closing(sqlite3.connect(app)) as cx, cx:
            cx.execute("CREATE TABLE settings(config_calibre_uuid, config_calibre_dir)")
            cx.execute("INSERT INTO settings VALUES ('demo',?)", (str(app.parent),))
        self.index = Mock(prefix='/indexes/books')
        self.index.identity.return_value = ('book-index', 'today')
        self.docs = {k: dict(id=k, title=str(k)) for k in range(1, 5)}
        self.index.request.side_effect = self.request
        self.downloads = 0
        options = dict(config_calibre_dir=str(app.parent), config_calibre_uuid='demo',
                       schedule_auto_maintenance=True, schedule_daily_paused=False,
                       config_restricted_column=0, config_use_google_drive=False)
        for binding in (patch.object(ub, 'app_DB_path', str(app)),
                        patch.object(cps.cli_param, 'gd_path', str(app.parent / 'gdrive.db'), create=True),
                        patch.dict('os.environ', CALIBRE_WEB_CREATORS=str(directory)),
                        patch.object(db.CalibreDB, 'config', config, create=True),
                        patch.object(gallery.meili_sync, '_Index', return_value=self.index),
                        patch.object(gallery.meili_sync, '_documents', return_value=self.docs),
                        patch.object(gallery.meili_sync, '_vector_target', return_value='embedder'),
                        patch.object(gallery.meili_sync.meili, 'is_enabled', return_value=True),
                        patch.object(intake_status, 'foreground', return_value=None),
                        *(patch.object(config, k, v, create=True) for k, v in options.items())):
            binding.start()
            self.addCleanup(binding.stop)
        self.path = gallery.snapshot_path()
        self.pending = self.path.with_suffix('.pending')

    def add_reader(self, key):
        with closing(Session(bind=self.engine)) as users:
            users.add(ub.User(id=key, name='reader' + str(key), email=str(key) + '@example.invalid',
                              role=constants.ROLE_VIEWER))
            if key == 2:
                users.add(ub.ArchivedBook(user_id=key, book_id=1, is_archived=True))
            users.commit()

    def request(self, method, route, **kwargs):
        self.assertEqual(method, 'GET')
        if route.endswith('/stats'):
            return dict(isIndexing=False, numberOfDocuments=4)
        self.assertTrue(kwargs['params']['retrieveVectors'])
        self.downloads += 1
        return dict(offset=0, total=4, results=[
            dict(row, _vectors=dict(embedder=dict(embeddings=[[1, row['id']]]))) for row in self.docs.values()])

    def test_unchanged_add_remove_and_reader_scope(self):
        self.assertEqual(gallery.refresh_gallery(config)['written'], 6)
        stamp = self.path.stat().st_mtime_ns
        with patch.object(intake_status, 'queue_gallery') as queued:
            self.assertEqual(gallery.refresh_gallery(config)['ranked'], 0)
            queued.assert_not_called()
        self.assertEqual(self.path.stat().st_mtime_ns, stamp)
        self.assertEqual(self.downloads, 1)
        self.add_reader(2)
        self.assertEqual(gallery.refresh_gallery(config)['written'], 4)
        with closing(sqlite3.connect(self.app)) as cx, cx:
            cx.execute('DELETE FROM user WHERE id=1')
        self.assertEqual(gallery.refresh_gallery(config)['removed'], 6)
        with closing(sqlite3.connect(self.path)) as cx:
            rows = set(cx.execute('SELECT scope,book FROM picks'))
        self.assertEqual(rows, {(scope_key(2, include_ai=ai), key) for key in (2, 4) for ai in (True, False)})
        with closing(sqlite3.connect(self.app)) as cx, cx:
            cx.execute('DELETE FROM user WHERE id=2')
        self.assertEqual(gallery.refresh_gallery(config)['removed'], 4)

    def test_changed_payload_with_intact_row_count_is_repaired(self):
        gallery.refresh_gallery(config)
        previous = gallery._previous(self.path)
        self.assertTrue(previous)
        with closing(sqlite3.connect(self.path)) as cx, cx:
            cx.execute("UPDATE picks SET data='bad' WHERE book=2")
        self.assertIsNone(gallery._previous(self.path))
        self.assertEqual(gallery.refresh_gallery(config)['ranked'], 6)
        self.assertEqual(gallery._previous(self.path), previous)
        self.assertEqual(gallery.refresh_gallery(config)['written'], 0)

    def test_pause_handoff_and_invalid_cache_recovery(self):
        self.path.write_bytes(b'corrupt')
        with patch.object(intake_status, 'foreground', return_value='reading'):
            self.assertTrue(gallery.refresh_gallery(config)['deferred'])
        self.assertEqual(self.path.read_bytes(), b'corrupt')
        self.assertTrue(self.pending.is_file())
        with intake_status.worker_lock(self.app):
            gallery.resume_gallery()
        self.assertEqual(self.downloads, 0)
        gallery.resume_gallery()
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.downloads, 1)
        gallery.resume_gallery()
        self.assertEqual(self.downloads, 1)
        self.assertEqual(gallery.refresh_gallery(config)['written'], 0)

    def test_library_and_remote_fences(self):
        gallery.refresh_gallery(config)
        original = self.path.read_bytes()
        with patch.object(config, 'config_calibre_uuid', 'other'):
            self.assertNotEqual(self.path, gallery.snapshot_path())
            with self.assertRaises(gallery.dbm.MaintenanceError):
                gallery.refresh_gallery(config)
        self.index.identity.side_effect = [('book-index', 'tomorrow'), ('book-index', 'changed')]
        with self.assertRaises(gallery.dbm.MaintenanceError):
            gallery.refresh_gallery(config)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(self.pending.is_file())

    def test_standalone_tags_signal_only_committed_changes(self):
        from scripts import local_tags_daily as tags
        args = SimpleNamespace(app=self.app, apply=True, output=self.app.parent)
        with patch.object(tags, '_journal', return_value=None), patch.object(
                tags, '_intake', return_value=(None, 'demo')), patch.object(tags, 'daily') as daily:
            daily.return_value = dict(changes=0)
            tags._run(args)
            self.assertFalse(self.pending.exists())
            daily.return_value = dict(changes=1)
            tags._run(args)
            tags._run(args)
        gallery.resume_gallery()
        self.assertEqual(self.downloads, 1)
        self.assertFalse(self.pending.exists())

    def test_daily_runs_after_processing_and_recovers_from_pause(self):
        from cps.tasks import daily_maintenance as daily

        cfg = SimpleNamespace(config_calibre_dir=str(self.app.parent), config_calibre_uuid='demo',
                              config_use_google_drive=False, schedule_auto_maintenance=True,
                              schedule_generate_book_covers=False, config_content_thumbs_enabled=False,
                              schedule_generate_series_covers=False, schedule_meilisearch_sync=True,
                              config_meilisearch_enabled=True, config_meilisearch_host='synthetic',
                              ai_search_enabled=True, schedule_daily_paused=False)
        coverage = dict.fromkeys(daily.thumbnail_coverage.FIELDS, 0)
        batch = Mock(items={})
        batch.processing.return_value = batch.finish.return_value = {}
        with (patch.object(cps.cli_param, 'settings_path', None, create=True),
              patch.object(daily.constants, 'CACHE_DIR', self.app.parent),
              patch.object(daily.dbm, 'maintain', return_value=({'rows': 0, 'books': 4}, None)),
              patch.object(daily, 'maintain_cache', return_value=({'unknown': 0}, None)),
              patch.object(daily.snapshots, 'prune', return_value={'removed': 0}),
              patch.object(daily.intake, 'Batch', return_value=batch),
              patch.object(daily.meili_sync, 'reconcile', return_value=(
                  dict(removed=0, uploaded=0, unknown=0), 'plan')),
              patch.object(daily.search_warmup, 'warm_async'),
              patch.object(daily.thumbnail_coverage, 'scan', return_value=(coverage, None, None)),
              patch.object(daily.catalog_changes, 'record'),
              patch.object(daily.maintenance_history, '_latest', None),
              patch.object(daily.DailyMaintenance, 'latest', None)):
            with patch.object(intake_status, 'foreground', return_value='search'):
                daily.DailyMaintenance(cfg).start(None)
                row = daily.DailyMaintenance.latest
                self.assertEqual(row['phase_states']['gallery'], 'deferred')
                self.assertTrue(self.pending.exists())
            gallery.resume_gallery()
            daily.DailyMaintenance(cfg).start(None)
            row = daily.DailyMaintenance.latest
            self.assertEqual(row['errors'], [])
            self.assertEqual(row['phase_states']['gallery'], 'unchanged')
            self.assertEqual(self.downloads, 1)
