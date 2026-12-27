"""CBZ moves and replacements share metadata but must not share unrelated pages."""
import os
from unittest import TestCase
from unittest.mock import patch

import test_archive_replacement as fixtures
from cps import content_thumbs as thumbs


class ArchiveIdentityTest(TestCase):
    def setUp(self):
        self.case = c = fixtures.ArchiveReplacementTest()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.replace(["red", "blue"])
        self.assertEqual(c.generate(), (2, 0, 0))
        self.first = c.folder / thumbs.content_thumb_key(17, 1, 160, "png")

    def move(self):
        c = self.case
        c.path = c.path.rename(c.path.with_name("renamed.cbz"))
        c.book.data[0].name = "renamed"
        os.utime(c.path, (1000, 1000))

    def test_move_reuses_bytes_and_idle_run_never_rehashes(self):
        c = self.case
        before = thumbs.source_revision(self.first)
        self.move()
        self.assertEqual(c.generate(), (0, 2, 0))
        with patch.object(thumbs, "_archive_digest", side_effect=AssertionError("hot path hash")):
            self.assertEqual(c.generate(), (0, 2, 0))
            self.assertGreater(c.color(160)[0], 240)
            self.assertEqual(c.client.get("/count").json["count"], 2)
            self.assertEqual(thumbs.read_cached_page_layout(c.task.cache, 17, c.path), "00")
        self.assertEqual(thumbs.source_revision(self.first), before)

    def test_same_size_and_mtime_replacement_invalidates_even_after_move(self):
        c = self.case
        self.move()
        self.assertEqual(c.generate(), (0, 2, 0))
        size = c.path.stat().st_size
        for inplace, color, channel in [(True, "lime", 1), (False, "blue", 2)]:
            images = c.replace([color, "red"], inplace)
            self.assertEqual(c.path.stat().st_size, size)
            self.assertEqual(c.generate(), (2, 0, 0))
            self.assertGreater(c.color(160)[channel], 240)
            self.assertEqual(c.client.get("/original/1").data, images[0])

    def test_newer_mtime_still_serves_verified_reader_thumbnail(self):
        c = self.case
        old = c.client.get("/toc").json["revision"]
        os.utime(c.path, None)
        self.assertEqual(c.generate(), (0, 2, 0))
        version = c.client.get("/toc").json["revision"]
        self.assertNotEqual(version, old)
        self.assertEqual(c.client.get("/toc?page=1&v=" + old).status_code, 404)
        with c.client.get("/toc?page=1&v=" + version) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, self.first.read_bytes())

    def test_intervening_thumbnail_write_is_not_certified_by_an_old_digest(self):
        c = self.case
        original = c.path.read_bytes()
        c.replace(["lime", "red"])
        self.assertGreater(c.color(160)[1], 240)
        c.path.write_bytes(original)
        os.utime(c.path, (1000, 1000))
        self.assertEqual(c.generate(), (1, 1, 0))
        self.assertGreater(c.color(160)[0], 240)

    def test_damaged_proof_falls_back_to_strict_freshness(self):
        c = self.case
        (c.folder / thumbs.ARCHIVE_PROOF).write_bytes(b'{"pages":')
        self.move()
        self.assertEqual(c.generate(), (2, 0, 0))
        self.assertEqual(c.generate(), (0, 2, 0))

    def test_change_while_verifying_never_rebinds_old_pages(self):
        c = self.case
        self.move()
        digest = thumbs._archive_digest

        def replace_after_hash(path, revision):
            result = digest(path, revision)
            c.replace(["blue", "lime"])
            return result

        with patch.object(thumbs, "_archive_digest", side_effect=replace_after_hash):
            with self.assertRaises(OSError):
                c.generate()
        self.assertEqual(c.generate(), (2, 0, 0))
        self.assertGreater(c.color(160)[2], 240)
