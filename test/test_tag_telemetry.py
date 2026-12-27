"""Exercise the standalone tag job with an isolated, web-managed intake database."""
from contextlib import closing
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_intake_processing
from scripts import local_tags_daily as tags


class TagTelemetryTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture = test_intake_processing.ProcessingTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.args = fixture.args
        self.args.library = self.args.library.resolve()
        self.case = fixture.case

    def recent(self):
        return tags.maintenance_events.recent(self.args.app, 'lib', 'tags')

    def add_verified(self, *books):
        for book in books:
            self.case.add(book)
        batch = self.case.plan()
        self.case.complete(batch)
        batch.finish(lambda: None)

    def test_preview_disabled_and_foreign_library_have_no_history(self):
        with patch.object(tags.maintenance_events, 'Journal') as journal:
            self.args.apply = False
            tags._run(self.args)
            self.args.apply = True
            with closing(sqlite3.connect(self.args.app)) as db, db:
                db.execute('UPDATE settings SET schedule_auto_maintenance=0')
            tags._run(self.args)
            self.case.db.execute("UPDATE library_id SET uuid='other'")
            self.case.db.commit()
            with self.assertRaises(ValueError):
                tags._run(self.args)
            journal.assert_not_called()

    def test_pause_does_not_load_the_model_or_write_tags(self):
        self.add_verified(11)
        events = tags.maintenance_events
        version = events.control(self.args.app, "lib")["version"]
        self.assertTrue(events.change_pause(self.args.app, "lib", version, 15))
        with patch.object(tags.batch, 'session', side_effect=AssertionError('model must stay offline')), \
                patch.object(tags.intake_status, 'pressure', return_value=None):
            tags._run(self.args)
        event = self.recent()[0]
        self.assertEqual((event["state"], event["reason"]), ("deferred", "paused"))
        self.assertEqual(event["counts"]["written"], 0)
        self.assertEqual(event["counts"]["inferred"], 0)

    def test_no_work_late_arrival_and_busy_reader(self):
        with patch.object(tags.batch, 'session', side_effect=AssertionError('model must stay offline')):
            tags._run(self.args)
            tags._run(self.args)
            idle = self.recent()[0]
            self.assertEqual(idle['state'], 'unchanged')
            for key in ('inferred', 'repeated', 'written', 'updated'):
                self.assertEqual(idle['counts'][key], 0)
            self.case.add(11)
            tags._run(self.args)
            self.assertEqual(self.recent()[0]['state'], 'deferred')
            self.add_verified()
            with patch.object(tags.intake_status, 'pressure', return_value='reading'):
                tags._run(self.args)
            event = self.recent()[0]
            self.assertEqual((event['state'], event['reason']), ('deferred', 'reading'))
            self.assertEqual(event['counts']['deferred'], 1)
            self.assertEqual(event['counts']['failed'], 0)

    def test_reused_checkpoint_and_actual_insert_count_are_independent(self):
        self.add_verified(11, 12)

        def generate(library, output, rules, folder, ready):
            folder.mkdir()
            self.fixture.write_plan(folder / 'plan.jsonl', 11)

        for book in tags.batch.books(self.args.library):
            identity = tags.batch.revision(self.args.library.parent, book)[1]
            checkpoint = tags.batch.checkpoint(self.args.output, identity)
            checkpoint.parent.mkdir(exist_ok=True)
            checkpoint.touch()
        with patch.object(tags.intake_status, 'pressure', return_value=None), \
                patch.object(tags.batch, 'read_result', side_effect=[(None, [1, 2, 3]), ValueError]), \
                patch('builtins.print'), \
                patch.object(tags.local_tags_plan, 'write_plan', side_effect=generate), \
                patch.object(tags.local_tags_stage, 'stage_batch', return_value=dict(changes=2, candidates=5)):
            tags._run(self.args)
        event = self.recent()[0]
        self.assertEqual(event['state'], 'partial')
        counts = event['counts']
        self.assertEqual((counts['completed'], counts['pages']), (1, 3))
        self.assertEqual((counts['inferred'], counts['repeated'], counts['reused']), (0, 0, 1))
        self.assertEqual((counts['written'], counts['candidates'], counts['failed']), (2, 5, 1))

    def test_already_completed_receipt_only_counts_actual_reinference(self):
        self.add_verified(11)
        tags.intake_status.Store(self.fixture.path, 'lib').publish({11: {'tags': 'done'}})
        self.args.model, self.args.threads = None, 1
        memory = SimpleNamespace(virtual_memory=lambda: SimpleNamespace(available=8 * 1024**3))
        with patch.dict(sys.modules, {'psutil': memory, 'numpy': object()}), \
                patch.object(tags.intake_status, 'pressure', return_value=None), \
                patch.object(tags.batch.shutil, 'disk_usage', return_value=SimpleNamespace(free=8 * 1024**3)), \
                patch.object(tags.batch, 'session'), patch.object(tags.batch, 'infer', side_effect=ValueError) as infer, \
                patch('builtins.print'):
            tags._run(self.args)
        infer.assert_called_once()
        event = self.recent()[0]
        self.assertEqual(event['state'], 'failed')
        self.assertEqual((event['counts']['inferred'], event['counts']['repeated']), (1, 1))
        self.assertIn('repeated', event['alerts'])

    def test_failure_is_redacted_and_propagated(self):
        self.add_verified(11)
        with patch.object(tags.batch, 'run', side_effect=RuntimeError('private file path')), \
                self.assertRaises(RuntimeError):
            tags._run(self.args)
        event = self.recent()[0]
        self.assertEqual(event['state'], 'failed')
        self.assertNotIn('private file path', str(event))

    def test_unavailable_journal_does_not_block_receipt_updates(self):
        (self.case.root / '.app.db.maintenance.db').mkdir()
        with self.assertLogs(tags.maintenance_events.__name__, level='WARNING'):
            tags._run(self.args)
        self.assertEqual(self.fixture.read()['processing']['tags'], 'done')
