import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "repack_cbz_store_avif.py"


class RepackCbzStoreAvifTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="repack-cbz-test-")

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def make_archive(self, name="book.cbz"):
        archive_path = Path(self.tmpdir) / name
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            info = zipfile.ZipInfo("001.avif")
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, b"avif-bytes" * 100)

            jpg = zipfile.ZipInfo("002.jpg")
            jpg.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(jpg, b"jpg-bytes" * 100)

            meta = zipfile.ZipInfo("ComicInfo.xml")
            meta.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(meta, b"<comic />")
        return archive_path

    def methods(self, archive_path):
        with zipfile.ZipFile(archive_path) as zf:
            return {info.filename: info.compress_type for info in zf.infolist()}

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            cwd=str(REPO_ROOT),
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def test_dry_run_does_not_change_archive_or_create_backup(self):
        archive_path = self.make_archive()

        result = self.run_script(self.tmpdir, "--dry-run")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.methods(archive_path)["001.avif"], zipfile.ZIP_DEFLATED)
        self.assertFalse(Path(str(archive_path) + ".bak").exists())
        self.assertIn("would_repack=1", result.stdout)

    def test_repack_stores_avif_and_keeps_non_avif_deflated(self):
        archive_path = self.make_archive()

        result = self.run_script(self.tmpdir)

        self.assertEqual(result.returncode, 0, result.stderr)
        methods = self.methods(archive_path)
        self.assertEqual(methods["001.avif"], zipfile.ZIP_STORED)
        self.assertEqual(methods["002.jpg"], zipfile.ZIP_DEFLATED)
        self.assertEqual(methods["ComicInfo.xml"], zipfile.ZIP_DEFLATED)
        self.assertTrue(Path(str(archive_path) + ".bak").exists())
        self.assertIn("repacked=1", result.stdout)

    def test_second_run_skips_already_converted_archive(self):
        archive_path = self.make_archive()
        first = self.run_script(self.tmpdir)
        second = self.run_script(self.tmpdir)

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.methods(archive_path)["001.avif"], zipfile.ZIP_STORED)
        self.assertIn("already_ok=1", second.stdout)


if __name__ == "__main__":
    unittest.main()
