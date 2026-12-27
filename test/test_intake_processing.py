"""Integration between the web worker and the standalone, offline tag job."""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_intake
from scripts import intake_status, local_tags_daily as daily


class ProcessingTest(unittest.TestCase):
    def setUp(self):
        self.case = c = test_intake.IntakeTest()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.args = args = SimpleNamespace(
            app=c.app, library=c.root / 'metadata.db', baseline=c.root / 'plan.jsonl',
            output=c.root, apply=True, policy=None)
        with closing(sqlite3.connect(c.app)) as db, db:
            db.execute("CREATE TABLE settings(config_calibre_uuid,config_calibre_dir,schedule_auto_maintenance)")
            db.execute("INSERT INTO settings VALUES ('lib',?,1)", (str(c.root),))
        self.write_plan(args.baseline, 10)
        self.path = c.plan().path

    def write_plan(self, path, book):
        file = self.case.root / f'{book}.cbz'
        st = file.stat()
        path.write_text(json.dumps(dict(book_id=book, book_uuid=str(book), size=st.st_size,
                                       inode=st.st_ino, mt=st.st_mtime_ns, ctime=st.st_ctime_ns, tags=[])) + '\n')

    def read(self, book=10):
        with closing(sqlite3.connect(self.path)) as db:
            return json.loads(db.execute("SELECT receipt FROM intake WHERE book=?", (book,)).fetchone()[0])

    def test_zero_tags_and_creator_results_survive_repeated_sync(self):
        with patch.object(daily.batch, 'run') as infer:
            daily.daily(self.args)
            self.assertEqual(self.read()['processing'], {'tags': 'done', 'proposals': 0})
            store = intake_status.Store(self.path, 'lib')
            store.publish({10: {'creator': 'unsigned', 'discovery': 'baseline'}})
            before = self.path.stat().st_mtime_ns
            daily.daily(self.args)
            self.assertEqual(before, self.path.stat().st_mtime_ns)
            self.assertEqual(self.read()['processing']['creator'], 'unsigned')
            infer.assert_not_called()
        self.assertEqual(self.case.plan().items, {})

    def test_late_arrivals_wait_and_failed_inference_never_looks_done(self):
        self.case.add(11)
        with patch.object(daily.batch, 'run', return_value={'failed': 1, 'ready': []}) as infer:
            self.assertEqual(daily.daily(self.args)['deferred'], 1)
            infer.assert_not_called()
            batch = self.case.plan()
            self.case.complete(batch)
            batch.finish(lambda: None)
            self.assertEqual(daily.daily(self.args)['failed'], 1)
            self.assertEqual(self.read(11)['processing']['tags'], 'failed')
            self.assertEqual(self.args.ids, [11])
            folder = self.case.root / 'daily' / '1'
            folder.mkdir()
            self.write_plan(folder / 'plan.jsonl', 11)
            daily.daily(self.args)
            self.assertEqual(self.read(11)['processing']['tags'], 'failed')
            (folder / 'plan.jsonl').rename(folder / 'committed.jsonl')
            daily.daily(self.args)
            self.assertEqual(self.read(11)['processing']['tags'], 'done')
            self.assertEqual(infer.call_count, 2)

    def test_bad_archive_and_unverified_replacement_are_not_sent_to_model(self):
        path = self.case.add(11)
        batch = self.case.plan()
        batch.items[11].update(archive='crc')
        batch.finish(lambda: None)
        with patch.object(daily.batch, 'run') as infer:
            self.assertEqual(daily.daily(self.args)['deferred'], 1)
            self.assertEqual(self.read(11)['processing']['tags'], 'blocked')
            path.write_bytes(b'fixed')
            batch = self.case.plan()
            self.case.complete(batch)
            batch.finish(lambda: None)
            path.write_bytes(b'other')
            self.assertEqual(daily.daily(self.args)['deferred'], 1)
            infer.assert_not_called()

    def test_preview_and_wrong_library_make_no_writes(self):
        self.args.apply = False
        daily.daily(self.args)
        self.assertNotIn('processing', self.read())
        self.args.apply = True
        self.case.db.execute("UPDATE library_id SET uuid='wrong'")
        self.case.db.commit()
        with self.assertRaises(ValueError):
            daily.daily(self.args)
        self.assertNotIn('processing', self.read())

    def test_race_and_guard_rollback(self):
        old = intake_status.Store(self.path, 'lib')
        daily.daily(self.args)
        with self.assertRaises(RuntimeError):
            old.publish({10: {'creator': 'ok'}})
        fresh = intake_status.Store(self.path, 'lib')
        with self.assertRaises(OSError):
            fresh.publish({10: {'creator': 'ok'}}, guard=lambda: (_ for _ in ()).throw(OSError()))
        self.assertEqual(self.read()['processing'], {'tags': 'done', 'proposals': 0})

    def test_reading_defers_tags_without_marking_failure_or_loading_model(self):
        self.case.add(11)
        batch = self.case.plan()
        self.case.complete(batch)
        batch.finish(lambda: None)
        with closing(sqlite3.connect(self.args.app)) as db, db:
            db.execute("CREATE TABLE comic_history(updated_at)")
            db.execute("INSERT INTO comic_history VALUES(datetime('now'))")
        with patch.object(daily.batch, 'session', side_effect=AssertionError('unexpected model')):
            result = daily.daily(self.args)
        self.assertEqual((result['paused'], result['deferred'], result['failed']), ('reading', 1, 0))
        self.assertEqual(self.read(11)['processing']['tags'], 'pending')

    def test_stage_failure_does_not_fail_unstarted_books(self):
        for book in (11, 12):
            self.case.add(book)
        batch = self.case.plan()
        self.case.complete(batch)
        batch.finish(lambda: None)
        result = dict(ready=[11], failed=0, pending=[12], paused='reading')
        with patch.object(daily.batch, 'run', return_value=result), \
                patch.object(daily.local_tags_plan, 'write_plan', side_effect=ValueError('plan')), \
                self.assertRaises(ValueError):
            daily.daily(self.args)
        self.assertEqual(self.read(11)['processing']['tags'], 'failed')
        self.assertEqual(self.read(12)['processing']['tags'], 'pending')

    def test_crash_and_recovery_then_replacement_protects_decisions(self):
        path = self.case.add(11)
        batch = self.case.plan()
        self.case.complete(batch)
        batch.finish(lambda: None)
        with patch.object(daily.batch, 'run', side_effect=RuntimeError('model')), self.assertRaises(RuntimeError):
            daily.daily(self.args)
        self.assertEqual(self.read(11)['processing']['tags'], 'failed')

        def stage(library, output, policy, folder, ready):
            folder.mkdir()
            self.write_plan(folder / 'plan.jsonl', 11)

        with patch.object(daily.batch, 'run', return_value=dict(ready=[11], failed=0)) as infer, \
                patch.object(daily.local_tags_plan, 'write_plan', side_effect=stage), \
                patch.object(daily.local_tags_stage, 'stage_batch', return_value=dict(applied=True)):
            daily.daily(self.args)
            self.assertEqual(self.read(11)['processing']['tags'], 'done')
            path.write_bytes(b'replacement')
            batch = self.case.plan()
            self.case.complete(batch)
            batch.finish(lambda: None)
            self.assertEqual(daily.daily(self.args)['processing']['updated'], 0)
            self.assertEqual(self.read(11)['processing'], {'tags': 'changed'})
            infer.assert_called_once()

    def test_missing_plan_identity_cannot_prove_completion(self):
        self.args.baseline.write_text(json.dumps(dict(book_id=10, book_uuid='10', tags=[])))
        daily.daily(self.args)
        self.assertNotEqual(self.read()['processing']['tags'], 'done')

    def test_baseline_metadata_change_keeps_committed_result_before_tag_job(self):
        daily.daily(self.args)
        self.case.db.execute("UPDATE books SET has_cover=0 WHERE id=10")
        self.case.db.commit()
        batch = self.case.plan()
        self.assertEqual(batch.items[10]['kind'], 'metadata')
        self.case.complete(batch)
        batch.finish(lambda: None)
        self.assertEqual(self.read()['processing'], {'tags': 'done', 'proposals': 0})

    def test_lock_is_shared_and_released(self):
        with intake_status.worker_lock(self.args.app):
            with self.assertRaises(BlockingIOError), intake_status.worker_lock(self.args.app):
                self.fail('overlap')
        with intake_status.worker_lock(self.args.app):
            self.assertTrue(self.path.is_file())

    def test_web_worker_reports_processing_without_new_archives(self):
        import test_daily_snapshot as fixture
        from cps import creator_directory
        worker = fixture.DailySnapshotTest()
        self.addCleanup(worker.doCleanups)
        worker.setUp()
        daily.daily(self.args)
        batch = self.case.plan()
        with patch.object(fixture.daily.dbm, 'maintain', return_value=({'rows': 1, 'books': 1}, None)), \
                patch.object(fixture.daily.intake, 'Batch', return_value=batch), \
                patch.object(creator_directory.cli_param, 'settings_path', None, create=True):
            worker.task.start(None)
        report = worker.task.latest
        self.assertEqual(report['errors'], [])
        self.assertEqual(report['intake']['checked'], 0)
        self.assertEqual(report['processing']['tags'], {'done': 1})
        self.assertEqual(self.read()['processing']['creator'], 'unavailable')
