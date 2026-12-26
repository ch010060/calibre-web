"""Exercise offline paths without downloading a model or opening a real library."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import local_tags_batch as batch, local_tags_daily as daily, local_tags_plan as plan


class OfflineTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.book = (7, 'abc', '', 'file')
        self.file = self.root / 'file.cbz'
        with ZipFile(self.file, 'w') as z:
            for name in ('10.avif', '2.jpg', '.cover.png', 'note.txt', '__MACOSX/1.jpg'):
                z.writestr(name, b'fixture')
        self.rules = self.root / 'policy.json'
        self.rules.write_text(json.dumps(dict(model_sha256=batch.MODEL, labels_sha256=batch.LABELS,
                                              width=batch.WIDTH)))
        self.args = SimpleNamespace(library=self.root/'metadata.db', baseline=self.root/'baseline',
                                    output=self.root, app=self.root/'app.db', policy=self.rules, apply=True)
        self.args.baseline.write_text('{"book_id":1, "book_uuid":"previous"}\n')

    def test_natural_order_and_sampler(self):
        with ZipFile(self.file) as z:
            self.assertEqual(batch.images(z), ['2.jpg', '10.avif'])
        for n in (1, 2, 3, 12, 33, 34, 35, 36, 44, 100, 806):
            pages = batch.sample_pages(n)
            self.assertEqual(pages, sorted(set(pages)))
            self.assertEqual(len(pages), n if n <= 2 else min(32, n-2))
            if n > 2:
                self.assertTrue(1 < pages[0] <= pages[-1] < n)

    def test_source_identity_and_wrong_model(self):
        identity = batch.revision(self.root, self.book)[1]
        key = batch.checkpoint(self.root, identity)
        for field in ('book_id', 'book_uuid', 'mt', 'ctime', 'inode', 'size', 'model', 'version'):
            self.assertNotEqual(key, batch.checkpoint(self.root, dict(identity, **{field: 'changed'})))
        self.rules.write_text('{"model_sha256":"wrong","labels_sha256":"","width":1}')
        with self.assertRaises(ValueError):
            plan.write_plan(self.args.library, self.root, self.rules, self.root/'unsafe')
        self.assertFalse((self.root/'unsafe').exists())

    def test_incremental_only_commits_after_success(self):
        def generate(library, output, rules, folder, ids):
            self.assertEqual(ids, [7])
            folder.mkdir()
            (folder/'plan.jsonl').write_text('{"book_id":7,"book_uuid":"abc"}\n')

        with patch.object(batch, 'books', return_value=[(1, 'previous', '', 'old'), self.book]), \
                patch.object(batch, 'run', return_value={'failed': 0, 'ready': [7]}) as run, \
                patch.object(plan, 'write_plan', side_effect=generate), \
                patch.object(daily.local_tags_stage, 'stage_batch', side_effect=[ValueError, {'applied': True}]):
            with self.assertRaises(ValueError):
                daily.daily(self.args)
            self.assertTrue(daily.daily(self.args)['applied'])
            self.assertEqual(daily.daily(self.args)['new'], 0)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(daily.additions(self.args.library, self.args.baseline, self.root/'daily'), [])

    def test_invalid_checkpoint_is_not_staged_even_if_present(self):
        identity = batch.revision(self.root, self.book)[1]
        path = batch.checkpoint(self.root, identity)
        path.parent.mkdir()
        path.touch()
        with patch.object(batch, 'books', return_value=[self.book]), \
                patch.object(batch, 'run', return_value={'failed': 1, 'ready': []}):
            self.assertEqual(daily.daily(self.args), {'new': 1, 'applied': False, 'failed': 1})
            self.assertEqual(daily.additions(self.args.library, self.args.baseline, self.root/'daily'), [self.book])
