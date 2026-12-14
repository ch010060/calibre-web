# SPDX-License-Identifier: GPL-3.0-or-later
"""Pin the shipped module even on systems without the optional compiler."""

import hashlib
from pathlib import Path
import unittest


MODULE = Path(__file__).resolve().parents[1] / "cps" / "static" / "js" / "kthoom-halftone.wasm"


class HalftoneModuleTest(unittest.TestCase):
    def test_shipped_module(self):
        digest = hashlib.sha256(MODULE.read_bytes()).hexdigest()
        self.assertEqual(
            digest,
            "5e37faabf84fc3e67afc162bc7d8db0f67b145d01bc7db26e9f08fe3363e9238",
            "Verify the kernel with scripts/halftone/build.py --check before updating this digest.",
        )
        worker = MODULE.with_name("kthoom-render-worker.js").read_text(encoding="utf-8")
        self.assertIn(MODULE.name + "?q=" + digest[:8], worker)


if __name__ == "__main__":
    unittest.main()
