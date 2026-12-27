"""Intake checks must validate source pages even when HTTP populated the cache."""
import hashlib
import os
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import test_archive_replacement as fixtures
from cps import content_thumbs as thumbs


class ArchiveCheckTest(TestCase):
    def setUp(self):
        self.case = c = fixtures.ArchiveReplacementTest()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.images = c.replace(["red", "blue"])
        self.row = {"check_archive": True, "expected_pages": 2, "expected_size": c.path.stat().st_size}
        c.task.intake = {17: self.row}

    def test_new_book_reads_each_page_once_and_compares_metadata(self):
        c = self.case
        self.row["revision"] = list(thumbs.source_revision(c.path))
        with patch.object(ZipFile, "read", autospec=True, side_effect=ZipFile.read) as read:
            self.assertEqual(c.generate(), (2, 0, 0))
            self.assertEqual(read.call_count, 2)
        self.assertEqual(self.row["archive"], "ok")
        self.assertEqual(self.row["checked_pages"], 2)
        self.assertEqual(self.row["pages"], 2)
        self.assertEqual(self.row["size"], c.path.stat().st_size)
        self.assertEqual(self.row["pages_status"], "ok")
        self.assertEqual(self.row["size_status"], "ok")
        self.assertEqual(self.row["sha256"], hashlib.sha256(c.path.read_bytes()).hexdigest())
        self.row.update(expected_pages=None, expected_size=12)
        with patch.object(thumbs, "_archive_digest", side_effect=AssertionError("duplicate digest")):
            self.assertEqual(c.generate(), (0, 2, 0))
        self.assertEqual(self.row["pages_status"], "unknown")
        self.assertEqual(self.row["size_status"], "mismatch")

    def test_only_trusted_move_skips_verification(self):
        c = self.case
        c.generate()
        self.row.update(move=True, previous_sha256=self.row["sha256"])
        os.utime(c.path, None)
        with patch.object(ZipFile, "read", side_effect=AssertionError("unnecessary page read")):
            self.assertEqual(c.generate(), (0, 2, 0))
        self.assertTrue(self.row["reused"])
        self.assertEqual(self.row["checked_pages"], 0)
        c.replace(["blue", "red"])
        c.task.intake = {}
        self.assertEqual(c.generate(), (2, 0, 0))
        c.task.intake = {17: self.row}
        self.assertEqual(c.generate(), (0, 2, 0))
        self.assertFalse(self.row["reused"])
        self.assertEqual(self.row["checked_pages"], 2)

    def test_cached_page_does_not_hide_crc_failure_or_pay_for_index_retry(self):
        c = self.case
        c.generate()
        page = self.images[1]
        c.path.write_bytes(c.path.read_bytes().replace(page, b"!" + page[1:]))
        for path in c.folder.glob("*.jpg"):
            os.utime(path, None)
        c.task.intake = {17: {"check_archive": False}}
        with patch.object(ZipFile, "read", side_effect=AssertionError("index retry")):
            self.assertEqual(c.generate(), (0, 2, 0))
        c.task.intake = {17: self.row}
        self.assertEqual(c.generate()[2], 1)
        self.assertEqual(self.row["archive"], "crc")
        self.assertEqual(self.row["bad_page"], 2)
        self.assertNotIn("sha256", self.row)

    def test_preflight_and_decoding_errors(self):
        c = self.case
        c.path.write_bytes(b"not a zip")
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "bad_zip")
        c.replace([])
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "empty")
        self.assertEqual(self.row["pages_status"], "mismatch")
        c.replace(["red"])
        with self.assertWarns(UserWarning), ZipFile(c.path, "a") as archive:
            archive.writestr("0.png", self.images[0])
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "duplicate")
        c.replace(["red"])
        raw = bytearray(c.path.read_bytes())
        raw[raw.index(b"PK\x01\x02") + 8] |= 1
        c.path.write_bytes(raw)
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "encrypted")
        with ZipFile(c.path, "w") as archive:
            archive.writestr("page.png", b"unreadable")
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "decode")
        self.assertEqual(self.row["bad_page"], 1)

    def test_missing_or_changed_source_not_certified(self):
        c = self.case
        self.row["revision"] = list(thumbs.source_revision(c.path))
        c.replace(["blue", "red"])
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "changed")
        c.path.rename(c.path.with_suffix(".missing"))
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "missing")

    def test_corrupt_nonpage_member_is_not_mistaken_for_a_page(self):
        c = self.case
        with ZipFile(c.path, "a") as archive:
            archive.writestr("ComicInfo.xml", b"<metadata/>")
        c.path.write_bytes(c.path.read_bytes().replace(b"<metadata/>", b"<corrupt!/>"))
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "crc")
        self.assertEqual(self.row["pages"], 2)
        self.assertNotIn("bad_page", self.row)

    def test_missing_cbz_cannot_be_certified_by_alternate_zip(self):
        c = self.case
        self.row.update(fmt="cbz", revision=None)
        c.path.rename(c.path.with_suffix(".zip"))
        c.book.data.append(type(c.book.data[0])(name="comic", format="ZIP"))
        self.assertEqual(c.generate(), (0, 0, 1))
        self.assertEqual(self.row["archive"], "missing")

    def test_archive_changed_while_rendering_is_not_accepted(self):
        c = self.case
        writer = c.task._write_thumbnail

        def replacing_writer(*args):
            result = writer(*args)
            c.replace(["blue", "red"])
            return result

        with patch.object(c.task, "_write_thumbnail", side_effect=replacing_writer):
            self.assertEqual(c.generate()[2], 1)
        self.assertEqual(self.row["archive"], "changed")
        self.assertNotIn("sha256", self.row)

    def test_cache_write_failure_is_retryable_not_a_bad_image(self):
        c = self.case
        with patch.object(c.task, "_publish", side_effect=PermissionError(13, "cache denied")):
            self.assertEqual(c.generate()[2], 2)
        self.assertEqual(self.row["archive"], "incomplete")
        self.assertNotIn("sha256", self.row)
