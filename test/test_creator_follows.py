"""The same account can use several devices without leaking arrivals into another account."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import scoped_session, sessionmaker
from werkzeug.exceptions import Conflict, Forbidden, NotFound

import cps
from cps import calibre_db, config, constants, creator_directory as directory, creator_follows as follows
from cps import creator_merges, db, ub
import test_discovery_input as fixture


class CreatorFollowsTest(TestCase):
    def setUp(self):
        case = fixture.DiscoveryInputTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.library, self.app, self.directory, _ = (path.resolve() for path in case.files)
        with closing(sqlite3.connect(self.library)) as cx:
            cx.executescript("CREATE TABLE library_id(uuid); INSERT INTO library_id VALUES ('demo');")
        self.engine = create_engine('sqlite:///' + str(self.app))
        self.addCleanup(self.engine.dispose)
        library_engine = create_engine('sqlite:///' + str(self.library))
        self.addCleanup(library_engine.dispose)
        ub.Base.metadata.create_all(self.engine)
        self.users = scoped_session(sessionmaker(bind=self.engine))
        self.books = scoped_session(sessionmaker(bind=library_engine))
        self.addCleanup(self.users.remove)
        self.addCleanup(self.books.remove)
        for n in (1, 2, 3):
            self.users.add(ub.User(id=n, name='reader' + str(n), email=str(n), sidebar_view=constants.SIDEBAR_AUTHOR,
                                   role=constants.ROLE_VIEWER | constants.ROLE_ADMIN))
        self.users.commit()
        for binding in (patch.object(ub, 'session', self.users),
                        patch.object(calibre_db, 'session', self.books, create=True),
                        patch.object(db.CalibreDB, 'config', config, create=True),
                        patch.object(config, 'config_calibre_dir', str(self.library.parent), create=True),
                        patch.object(config, 'config_calibre_uuid', 'demo', create=True),
                        patch.object(config, 'config_restricted_column', 0, create=True),
                        patch.dict('os.environ', CALIBRE_WEB_CREATORS=str(self.directory))):
            binding.start()
            self.addCleanup(binding.stop)
        profile = dict(aliases=[], related=[], primary=[], urls=[], books=[1], image='', kind='作者')
        self.data = dict(profiles={'a1': dict(profile, name='Alpha', ids=[1, 11]),
                                   'a2': dict(profile, name='Beta', ids=[2]),
                                   'g1': dict(profile, name='Team', kind='社團')},
                         original={'1': 'a1', '11': 'a1', '2': 'a2'},
                         books={'1': dict(uuid='a', credits=[['a1', 'Alpha'], ['a2', 'Beta']], circles=['g1'])})
        self.save()
        self.store = SimpleNamespace(library='demo', books={1: dict(uuid='a', fmt='cbz')},
                                     receipts={1: dict(kind='baseline', processing=dict(creator='ok'), sha256='first')})

    def save(self):
        with closing(sqlite3.connect(self.directory)) as cx, cx:
            for k, v in self.data.items():
                cx.execute('UPDATE directory SET value=? WHERE key=?', (json.dumps(v), k))
        directory.snapshot.cache_clear()
        directory.edited_catalog.cache_clear()

    def add(self, i, keys=('a1',), digest=None):
        uid = 'new-' + str(i)
        with closing(sqlite3.connect(self.library)) as cx, cx:
            cx.execute("INSERT INTO books VALUES (?,?,?,'P',0)", (i, uid, str(i)))
        for key in keys:
            self.data['profiles'][key]['books'] = self.data['profiles'][key]['books'] + [i]
        self.data['books'][str(i)] = dict(uuid=uid, credits=[[k, k] for k in keys if k.startswith('a')],
                                         circles=[k for k in keys if k.startswith('g')])
        self.save()
        self.store.books[i] = dict(uuid=uid, fmt='cbz')
        self.store.receipts[i] = dict(kind='new', archive='ok', processing=dict(creator='ok'), sha256=digest)

    def api(self, key=None, payload=None, user=1):
        with cps.app.test_request_context('/' + ('?key=' + key if key else ''),
                                          method='POST' if payload else 'GET', json=payload):
            cps.lm._update_request_context_with_user(self.users.query(ub.User).filter_by(id=user).one())
            reply = follows.response()
            self.assertEqual(reply.headers['Cache-Control'], 'private, no-store')
            return reply.get_json()

    def change(self, key, mode='on', user=1):
        return self.api(payload=dict(self.api(key, user=user), mode=mode), user=user)

    def run_daily(self):
        return follows.refresh(self.store, lambda: None)

    def test_follow_watermark_alias_reasons_and_seen(self):
        self.add(5)
        self.assertEqual(self.change('a11')['key'], 'a1')
        self.change('a1')
        self.change('g1')
        self.change('a2')
        self.assertEqual(self.run_daily()['sent'], 0)
        self.add(6, ('a1', 'a2', 'g1'), 'second')
        self.assertEqual(self.run_daily()['sent'], 1)
        self.assertEqual(self.api()['items'][0]['reasons'], ['a1', 'a2', 'g1'])
        self.assertEqual(self.api(user=2)['unseen'], 0)
        with self.assertRaises(NotFound):
            self.api(payload={'seen': ['new-6']}, user=2)
        with self.assertRaises(NotFound):
            self.api(payload={'seen': ['new-6', 'missing']})
        self.assertEqual(self.api()['unseen'], 1)
        for _ in range(2):
            self.assertEqual(self.api(payload={'seen': ['new-6']})['unseen'], 0)
        self.assertEqual(self.users.query(ub.ReadBook).count(), 0)
        self.assertEqual(self.users.query(ub.PersonalShelf).count(), 0)
        self.add(7, digest='second')
        self.store.receipts[6].update(kind='source', sha256='replacement')
        self.assertEqual(self.run_daily()['sent'], 0)
        self.assertEqual(self.run_daily(), dict(added=0, updated=0, sent=0))

    def test_actual_merge_and_undo_restore_raw_choices(self):
        self.change('a1', user=2)
        self.change('a2')
        self.change('a1')
        self.change('a1', 'paused')
        previous = self.api('a2')
        with cps.app.test_request_context('/'):
            cps.lm._update_request_context_with_user(self.users.query(ub.User).filter_by(id=1).one())
            plan = creator_merges.preview(directory.catalog(), 'a1', ['a2'])
            op = creator_merges.merge('a1', ['a2'], plan['version'])
        self.assertEqual(len(self.api()['follows']), 1)
        with self.assertRaises(Conflict):
            self.api(payload=dict(previous, mode='off'))
        self.add(5, ('a2',))
        self.assertEqual(self.run_daily()['sent'], 2)
        self.assertEqual(self.api()['items'][0]['reasons'], ['a1'])
        with cps.app.test_request_context('/'):
            cps.lm._update_request_context_with_user(self.users.query(ub.User).filter_by(id=1).one())
            creator_merges.undo(op)
        self.assertEqual(self.api('a2'), previous)
        self.assertEqual(self.api('a1')['mode'], 'paused')
        self.assertEqual(self.api()['items'][0]['reasons'], ['a2'])
        self.assertEqual(self.api(user=2)['unseen'], 0)
        self.assertEqual(self.run_daily()['sent'], 0)

    def test_device_account_and_batch_visibility(self):
        self.change('a1')
        self.add(5)
        self.assertEqual(self.run_daily()['sent'], 1)
        with cps.app.test_request_context('/?keys=a11,a1,g1,missing&account=1'):
            cps.lm._update_request_context_with_user(self.users.query(ub.User).filter_by(id=1).one())
            rows = follows.response().get_json()
            self.assertEqual(set(rows), {'a11', 'a1', 'g1'})
            self.assertEqual(rows['a11'], rows['a1'])
            self.assertEqual(rows['a1']['mode'], 'on')
            self.assertEqual(rows['g1']['mode'], 'off')
            self.assertEqual(follows.home_arrivals({5: {'uuid': 'new-5'}}), [5])
            self.assertEqual(follows.home_arrivals({5: {'uuid': 'replacement'}}), [])
        with cps.app.test_request_context('/?account=2', method='POST', json={'seen': ['new-5']}):
            cps.lm._update_request_context_with_user(self.users.query(ub.User).filter_by(id=1).one())
            with self.assertRaises(Conflict):
                follows.response()
        self.assertEqual(self.api()['unseen'], 1)

    def test_concurrent_devices_and_stale_replays(self):
        initial = self.api('a1')
        def device(key):
            try:
                return self.change(key)
            finally:
                self.users.remove()
                self.books.remove()
        with ThreadPoolExecutor(max_workers=3) as pool:
            one, two, group = pool.map(device, ['a1', 'a11', 'g1'])
        self.assertEqual(one, two)
        self.assertEqual(len(self.api()['follows']), 2)
        self.change('a1', 'paused')
        with self.assertRaises(Conflict):
            self.api(payload=dict(one, mode='off'))
        self.add(5)
        self.assertEqual(self.run_daily()['sent'], 0)
        self.change('a1', 'off')
        with self.assertRaises(Conflict):
            self.api(payload=dict(initial, mode='on'))
        self.add(6)
        self.change('a1')
        self.add(7)
        self.assertEqual(self.run_daily()['sent'], 1)
        self.assertEqual(self.api()['items'][0]['book'], 7)
        self.assertEqual(self.api('g1'), group)

    def test_pause_preserves_unseen_but_refollow_starts_fresh(self):
        self.change('a1')
        self.add(5)
        self.assertEqual(self.run_daily()['sent'], 1)
        self.change('a1', 'paused')
        self.add(6)
        self.change('a1')
        self.assertEqual(self.run_daily()['sent'], 0)
        self.assertEqual(self.api()['unseen'], 1)
        self.change('a1', 'off')
        self.change('a1')
        self.assertEqual(self.api()['unseen'], 0)
        self.add(7)
        self.assertEqual(self.run_daily()['sent'], 1)
        self.assertEqual(self.api()['unseen'], 1)

    def test_retry_is_atomic_and_does_not_replay_back_catalog(self):
        self.change('a1')
        self.add(5)
        self.store.receipts[5]['processing']['creator'] = 'stale'
        self.assertEqual(self.run_daily()['sent'], 0)
        self.store.receipts[5]['processing']['creator'] = 'ok'
        self.store.receipts[5]['archive'] = 'crc'
        self.assertEqual(self.run_daily()['sent'], 0)
        self.store.receipts[5]['archive'] = 'ok'
        guard = Mock(side_effect=[None, RuntimeError('changed')])
        with self.assertRaises(RuntimeError):
            follows.refresh(self.store, guard)
        self.assertEqual(self.api()['unseen'], 0)
        self.assertEqual(self.run_daily()['sent'], 1)
        self.users.add(ub.ArchivedBook(user_id=1, book_id=5, is_archived=True))
        self.users.commit()
        self.assertEqual(self.api()['unseen'], 0)
        with self.assertRaises(NotFound):
            self.api(payload={'seen': ['new-5']})
        with patch.object(config, 'config_calibre_uuid', 'different'), self.assertRaises(Conflict):
            self.api()
        with patch.object(ub.User, 'role_viewer', return_value=False), self.assertRaises(Forbidden):
            self.api()

    def test_daily_after_processing_retries_without_search(self):
        with patch.object(cps.cli_param, 'gd_path', str(self.app.parent / 'gdrive.db'), create=True):
            from cps.tasks import daily_maintenance as daily

        self.change('a1')
        self.add(5)
        cfg = SimpleNamespace(config_calibre_dir=str(self.app.parent), config_calibre_uuid='demo',
                              schedule_auto_maintenance=True, config_use_google_drive=False,
                              schedule_generate_book_covers=False, config_content_thumbs_enabled=False,
                              schedule_generate_series_covers=False, schedule_meilisearch_sync=False)
        batch = daily.intake.Batch.__new__(daily.intake.Batch)
        batch.path = self.app.with_name('.app.db.intake.db')
        batch.library, batch.directory, batch.items, batch.finish = 'demo', self.app.parent, {}, Mock(return_value={})
        with closing(sqlite3.connect(batch.path)) as cx, cx:
            cx.execute('CREATE TABLE intake (library, book PRIMARY KEY, signature, receipt)')
            cx.executemany('INSERT INTO intake VALUES (?,?,?,?)', [
                ('demo', i, json.dumps(b), json.dumps(dict(self.store.receipts[i], processing={})))
                for i, b in self.store.books.items()])
        with (patch.object(ub, 'app_DB_path', str(self.app)),
              patch.object(cps.cli_param, 'settings_path', str(self.app), create=True),
              patch.object(daily.constants, 'CACHE_DIR', self.app.parent),
              patch.object(daily.dbm, 'maintain', return_value=({'rows': 0, 'books': 5}, None)),
              patch.object(daily, 'maintain_cache', return_value=({'unknown': 0}, None)),
              patch.object(daily.snapshots, 'prune', return_value={'removed': 0}),
              patch.object(daily.intake, 'Batch', return_value=batch),
              patch.object(daily.intake.intake_creators, 'collect', side_effect=lambda *a, **kw: {
                  i: dict(creator='ok') for i in self.store.books}),
              patch.object(daily.thumbnail_coverage, 'scan', return_value=(
                  dict.fromkeys(daily.thumbnail_coverage.FIELDS, 0), None, None)),
              patch.object(daily.catalog_changes, 'record'),
              patch.object(daily.maintenance_history, '_latest', None),
              patch.object(daily.DailyMaintenance, 'latest', None),
              patch.object(daily.meili_sync, 'reconcile') as search):
            with patch.object(directory, 'catalog', return_value=None):
                daily.DailyMaintenance(cfg).start(None)
                self.assertEqual(daily.DailyMaintenance.latest['phase_states']['creator_inbox'], 'partial')
            for expected in (1, 0):
                daily.DailyMaintenance(cfg).start(None)
                row = daily.DailyMaintenance.latest
                self.assertEqual(row['errors'], [])
                self.assertEqual(row['creator_inbox']['sent'], expected)
            search.assert_not_called()

    def test_snapshot_preserves_follows_watermarks_and_seen(self):
        from cps import database_maintenance as dbm, snapshots

        self.change('a1')
        self.add(5)
        self.run_daily()
        self.api(payload={'seen': ['new-5']})
        with closing(sqlite3.connect(self.app)) as cx, cx:
            cx.execute('CREATE TABLE settings(config_calibre_dir,config_calibre_uuid)')
            cx.execute("INSERT INTO settings VALUES (?,'demo')", (str(self.app.parent),))
        label = dbm.backup_pair(self.app, self.library, 'demo')
        snapshots.verify_pair(self.app, 'demo', label)
        restored = snapshots.snapshot_folder(self.app, label) / 'app.db'
        with closing(sqlite3.connect(restored)) as copy, closing(sqlite3.connect(self.app)) as original:
            for table in ('creator_follow', 'library_arrival', 'creator_inbox'):
                query = 'SELECT * FROM ' + table
                rows = original.execute(query).fetchall()
                self.assertTrue(rows)
                self.assertEqual(rows, copy.execute(query).fetchall())
