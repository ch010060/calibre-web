"""No library, browser or network needed to exercise acceptance failures."""
import os
from unittest import TestCase
from unittest.mock import patch

from scripts import private_regression


class RegressionTest(TestCase):
    def test_private_cli_blocks_ci_before_opening_a_file(self):
        with patch.dict(os.environ, CI="true"), patch("sys.argv", ["check", "absent.json"]), \
                patch("sys.stderr"), self.assertRaises(SystemExit) as exit_code:
            private_regression.main()
        self.assertEqual(exit_code.exception.code, 2)

    def test_ranking_change_fails_even_with_the_same_hit_rate(self):
        metrics = dict(books=3, queries=2, scored=1, hits=1, sha256="sample", p95_ms=10)
        reference = dict(metrics, max_p95_ms=15)
        private_regression.check(metrics, reference)
        for change in (dict(sha256="different"), dict(hits=0), dict(books=2), dict(p95_ms=16)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                private_regression.check(dict(metrics, **change), reference)
