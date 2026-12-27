import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import creator_maintenance as jobs


class CreatorMaintenanceTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = self.root / 'catalog.db'
        self.state = self.root / 'state.db'
        self.state.touch()
        self.edits = self.root / 'edits.db'
        self.sha = hashlib.sha256(b'art').hexdigest()
        self.cx = sqlite3.connect(self.catalog)
        self.addCleanup(self.cx.close)
        self.cx.execute('CREATE TABLE directory(key TEXT PRIMARY KEY,value TEXT)')
        self.cx.execute('CREATE TABLE photos(hash TEXT PRIMARY KEY,mime TEXT,image BLOB)')
        self.cx.execute('INSERT INTO photos VALUES (?,?,?)', (self.sha, 'image/jpeg', b'art'))
        self.reference(None)

    def reference(self, sha):
        with self.cx:
            self.cx.execute("INSERT OR REPLACE INTO directory VALUES ('profiles',?)",
                            (json.dumps({'a1': {'review': {'alternative': sha}}}),))

    def run_daily(self, guard=lambda: None):
        return jobs.run_daily(self.catalog, self.root, self.edits, self.state, guard=guard)

    def test_quarantine_and_return_only_after_continuous_absence(self):
        def sweep(day):
            return jobs.recycle(self.catalog, self.state, day * 86400, lambda: None)
        self.assertEqual(sweep(1)['pending'], 1)
        before = self.state.stat().st_mtime_ns
        self.assertEqual(sweep(2)['retired'], 0)
        self.assertEqual(self.state.stat().st_mtime_ns, before)
        self.reference(self.sha)
        self.assertEqual(sweep(40)['pending'], 0)
        self.reference(None)
        self.assertEqual(sweep(41)['retired'], 0)
        self.assertEqual(sweep(71)['retired'], 1)
        self.assertEqual(self.cx.execute('SELECT count(*) FROM photos').fetchone()[0], 0)
        self.reference(self.sha)
        self.assertEqual(sweep(72)['restored'], 1)
        self.assertEqual(self.cx.execute('SELECT image FROM photos').fetchone()[0], b'art')
        self.assertEqual(sweep(73)['restored'], 0)

    def test_invalid_bytes_and_changed_library_roll_back(self):
        jobs.recycle(self.catalog, self.state, 0, lambda: None)
        with self.cx:
            self.cx.execute("UPDATE photos SET image=x'12'")
        with self.assertRaises(ValueError):
            jobs.recycle(self.catalog, self.state, 31 * 86400, lambda: None)
        self.assertEqual(self.cx.execute('SELECT image FROM photos').fetchone()[0], b'\x12')
        with self.cx:
            self.cx.execute("UPDATE photos SET image=?", (b'art',))
        def stop():
            raise RuntimeError('changed')
        with self.assertRaises(RuntimeError):
            jobs.recycle(self.catalog, self.state, 31 * 86400, stop)
        self.assertEqual(self.cx.execute('SELECT image FROM photos').fetchone()[0], b'art')

    def test_pair_order_and_manual_conflict(self):
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute('CREATE TABLE discovery_candidates(key TEXT,kind TEXT,value TEXT)')
            db.executemany("INSERT INTO discovery_candidates VALUES ('a2',?, 'a1')", [('alias',), ('merge',)])
        with closing(sqlite3.connect(self.edits)) as db, db:
            db.execute('CREATE TABLE edits(key TEXT)')
            db.execute("INSERT INTO edits VALUES ('a2')")
        self.assertEqual(jobs.merge_counts(self.state, self.edits), {'pairs': 1, 'manual': 1})
        jobs.ignore_pair(self.state, 'a1', 'a2')
        jobs.ignore_pair(self.state, 'a2', 'a1')
        self.assertEqual(jobs.merge_counts(self.state, self.edits)['pairs'], 0)
        jobs.ignore_pair(self.state, 'a2', 'a1', False)
        with closing(sqlite3.connect(self.state)) as db:
            self.assertEqual(db.execute('SELECT kind FROM discovery_candidates').fetchall(), [('alias',)])
            self.assertFalse(db.execute('SELECT * FROM ignored_pairs').fetchall())
        with self.assertRaises(ValueError):
            jobs.ignore_pair(self.state, 'a2', 'g1')

    def test_pause_between_books_stops_ocr_and_external_requests(self):
        paused = False

        def scan(*args, pause, **kwargs):
            nonlocal paused
            self.assertIsNone(pause())
            paused = True
            return {'checked': 1, 'paused': pause()}

        with patch.object(jobs, 'discover', side_effect=scan), patch.object(jobs, 'foreground', return_value=None), \
                patch.object(jobs, 'refresh_sources') as sources:
            report = jobs.run_daily(self.catalog, self.root, self.edits, self.state, guard=lambda: None,
                                    pause=lambda: 'paused' if paused else None)
            self.assertEqual(report['discovery'], {'checked': 1, 'paused': 'paused'})
            sources.assert_not_called()

    def test_budget_concurrency_and_source_errors(self):
        def scan(*args, **kwargs):
            self.assertEqual(self.run_daily(), {'busy': True})
            return {'checked': 1}
        with patch.object(jobs, 'discover', side_effect=scan), \
                patch.object(jobs, 'merge_counts', return_value={}), \
                patch.object(jobs, 'refresh_sources', side_effect=ValueError('private')) as sources:
            with patch.object(jobs.time, 'monotonic', side_effect=[0, 999]):
                self.assertTrue(self.run_daily()['deferred'])
                sources.assert_not_called()
            result = self.run_daily()
            self.assertEqual(result['sources'], {'error': 'ValueError'})
            self.assertEqual(result['discovery']['checked'], 1)
            self.assertEqual(result['photos']['pending'], 1)
            with self.assertRaisesRegex(RuntimeError, 'changed'):
                self.run_daily(lambda: (_ for _ in ()).throw(RuntimeError('changed')))

    def test_wrong_state_path(self):
        with self.assertRaises(ValueError):
            jobs.run_daily(self.catalog, self.root, self.edits, self.catalog, guard=lambda: None)
