"""Apple Vision batch and cache tests, including hosts without Swift."""
import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.creator_vision import analyze


class CreatorVisionTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name) / 'vision.db'
        self.paths = {'a' * 64: Path('private cover.jpg'), 'b' * 64: Path('invalid.jpg')}

    @patch('scripts.creator_vision.subprocess.run')
    def test_batch_caches_geometry_and_retries_skipped_images(self, swift):
        rows = {'a' * 64: {'rects': [[0.3, 0.5, 0.2, 0.1]], 'text': []}}
        swift.return_value.stdout = json.dumps(rows)
        self.assertEqual(analyze(self.paths, self.cache), rows)
        swift.assert_called_once()
        self.assertEqual(json.loads(swift.call_args.kwargs['input']), {k: str(p) for k, p in self.paths.items()})
        self.assertNotIn(b'private cover.jpg', self.cache.read_bytes())

        swift.reset_mock()
        self.assertEqual(analyze({'a' * 64: Path('renamed.jpg')}, self.cache), rows)
        swift.assert_not_called()
        swift.return_value.stdout = '{}'
        self.assertEqual(analyze(self.paths, self.cache), rows)
        self.assertEqual(json.loads(swift.call_args.kwargs['input']), {'b' * 64: 'invalid.jpg'})

    @patch('scripts.creator_vision.subprocess.run')
    def test_vision_failures_are_visible(self, swift):
        for error in (FileNotFoundError(), subprocess.CalledProcessError(1, 'swift')):
            swift.side_effect = error
            with self.assertRaisesRegex(RuntimeError, 'Apple Vision'):
                analyze(self.paths, self.cache)

    def test_rejects_identifiable_cache_keys(self):
        with self.assertRaises(ValueError):
            analyze({'private cover.jpg': Path('cover.jpg')}, self.cache)
        self.assertFalse(self.cache.exists())
