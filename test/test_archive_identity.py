"""CBZ moves and replacements share metadata but must not share unrelated pages."""
import os
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_archive_replacement as fixtures
from cps import content_thumbs as thumbs
from scripts import volume_identity


class VolumeIdentityTest(TestCase):
    def test_binding_requires_unique_valid_uuids_and_devices(self):
        key = '12345678-1234-1234-1234-123456789abc'
        other = '22345678-1234-1234-1234-123456789abc'
        for invalid in ({key: 3, other: 3}, {key: False}, {key: -1}, {'bad': 2}, {}):
            with self.assertRaises(ValueError):
                volume_identity.parse_bindings(invalid)

    def test_same_device_number_is_not_authority(self):
        stamp = SimpleNamespace(st_dev=7, st_ino=8, st_mtime_ns=9, st_size=10, st_ctime_ns=11)
        first, second = bytes(range(16)), bytes(range(1, 17))
        with patch.object(volume_identity, '_BINDINGS', {first: 5}), \
                patch.object(volume_identity, '_volume_uuid', side_effect=[first, second, OSError]):
            self.assertEqual(volume_identity.file_revision('book', stamp), (5, 8, 9, 10, 11))
            stamp.st_dev = 5
            self.assertNotEqual(volume_identity.file_revision('book', stamp)[0], 5)
            with self.assertRaises(OSError):
                volume_identity.file_revision('book', stamp)

    def test_real_file_and_directory_volume(self):
        device = os.stat(__file__).st_dev
        if sys.platform != 'darwin':
            self.assertEqual(thumbs.source_revision(__file__)[0], device)
            return
        self.assertEqual(volume_identity._volume_uuid(__file__, device),
                         volume_identity._volume_uuid(os.path.dirname(__file__), device))
        with self.assertRaises(OSError):
            volume_identity._volume_uuid(__file__, device + 1)


class ArchiveIdentityTest(TestCase):
    def test_remount_reuses_layout_pages_and_proof_but_not_a_replacement(self):
        c = self.case
        before = thumbs.archive_version(c.path)
        previous = thumbs.source_revision(c.path)[0]
        key = bytes(range(16))
        original = volume_identity.file_revision

        def remounted(path, entry):
            stamp = SimpleNamespace(st_dev=entry.st_dev + 1, st_ino=entry.st_ino, st_size=entry.st_size,
                                    st_mtime_ns=entry.st_mtime_ns, st_ctime_ns=entry.st_ctime_ns)
            return original(path, stamp)

        with patch.object(volume_identity, '_BINDINGS', {key: previous}), \
                patch.object(volume_identity, '_volume_uuid', return_value=key), \
                patch.object(thumbs, 'file_revision', side_effect=remounted):
            with patch.object(thumbs, '_archive_digest', side_effect=AssertionError('rehash')):
                self.assertEqual(thumbs.archive_version(c.path), before)
                self.assertEqual(thumbs.read_cached_page_layout(c.task.cache, 17, c.path), '00')
                self.assertEqual(c.generate(), (0, 2, 0))
            c.replace(['lime', 'red'], True)
            self.assertNotEqual(thumbs.archive_version(c.path), before)
            self.assertEqual(c.generate(), (2, 0, 0))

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

    def test_http_repair_is_immediately_reusable_by_reader_and_worker(self):
        c = self.case
        self.first.rename(c.folder / "saved-page")
        with patch.object(thumbs, "_archive_digest", side_effect=AssertionError):
            self.assertGreater(c.color(160)[0], 240)
            stamp = thumbs.source_revision(self.first)
            version = c.client.get("/toc").json["revision"]
            with c.client.get("/toc?page=1&v=" + version) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, self.first.read_bytes())
            self.assertGreater(c.color(160)[0], 240)
            self.assertEqual(c.generate(), (0, 2, 0))
            self.assertEqual(thumbs.source_revision(self.first), stamp)

    def test_reselect_older_file_checks_proof_before_timestamp(self):
        c = self.case
        original = c.path
        c.path = original.with_name("another.cbz")
        c.book.data[0].name = c.path.stem
        c.replace(["lime", "red"])
        self.assertEqual(c.generate(), (2, 0, 0))
        self.assertGreater(c.color(160)[1], 240)
        c.path = original
        c.book.data[0].name = original.stem
        version = c.client.get("/toc").json["revision"]
        with c.client.get("/toc?page=1&v=" + version) as response:
            self.assertEqual(response.status_code, 204)
        self.assertEqual(c.generate(), (2, 0, 0))
        self.assertGreater(c.color(160)[0], 240)
        self.assertEqual(c.generate(), (0, 2, 0))

    def test_reselect_before_worker_keeps_new_page_out_of_old_edition(self):
        self._preview_shorter_edition()

    def test_unseeded_layout_protects_pages_during_preview(self):
        (self.case.folder / thumbs.ARCHIVE_PROOF).rename(self.case.folder / "saved-proof")
        self._preview_shorter_edition()

    def _preview_shorter_edition(self):
        c = self.case
        original = c.path
        c.path = original.with_name("short.cbz")
        c.book.data[0].name = c.path.stem
        c.replace(["lime"])
        self.assertEqual(c.client.get("/count").json["count"], 1)
        self.assertGreater(c.color(160)[1], 240)
        c.path = original
        c.book.data[0].name = original.stem
        self.assertEqual(c.client.get("/count").json["count"], 2)
        self.assertGreater(c.color(160)[0], 240)

    def test_legacy_previews_cannot_override_restored_pages(self):
        c = self.case
        original = c.path
        c.path = original.with_name("green.cbz")
        c.book.data[0].name = c.path.stem
        pages = c.replace(["lime", "red"])
        self.assertEqual(c.generate(), (2, 0, 0))
        (c.folder / thumbs.content_original_key(17, 1, "png")).write_bytes(pages[0])
        (c.folder / thumbs.content_thumb_key(17, 1, 512, "png")).write_bytes(self.first.read_bytes())
        # Simulate a library whose layout exists but the digest has not been backfilled.
        (c.folder / thumbs.ARCHIVE_PROOF).rename(c.folder / "saved-proof")
        c.path = original
        c.book.data[0].name = original.stem
        self.assertEqual(c.generate(), (2, 0, 0))
        self.assertGreater(c.color(512)[0], 240)
        self.assertGreater(c.color(320)[0], 240)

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
