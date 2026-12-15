"""Exercise the two metadata task modes with an in-memory catalog only."""
import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from lxml import etree
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import cps
from cps import db
from cps.services.worker import STAT_FAIL, STAT_FINISH_SUCCESS

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps.tasks import metadata_backup


class MetadataBackupTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.engine = create_engine("sqlite://", execution_options={"schema_translate_map": {"calibre": None}})
        self.addCleanup(self.engine.dispose)
        db.Base.metadata.create_all(self.engine)
        self.library = db.CalibreDB()
        self.library.session = sessionmaker(bind=self.engine, expire_on_commit=False)()
        self.addCleanup(self.library.session.close)
        self.session = self.library.session
        author = db.Authors('Test "A" Jones', "Jones", "")
        tag = db.Tags("Demo")
        for key in (1, 2):
            stamp = datetime(2020, 1, key)
            book = db.Books("Fixture & 書 %d" % key, "Fixture", "Jones", stamp, stamp, "1", stamp,
                            str(key), None, [], [])
            book.id = key
            book.uuid = "uuid-%d" % key
            book.authors = [author]
            book.tags = [tag]
            self.session.add(book)
        self.session.commit()
        self.first = self.root / "1" / "metadata.opf"
        self.first.parent.mkdir()
        self.second = self.root / "2" / "metadata.opf"

    def task(self, queue=False):
        config = SimpleNamespace(config_calibre_dir=str(self.root), config_use_google_drive=False)
        with patch.object(metadata_backup, "config", config), patch.object(db, "CalibreDB", return_value=self.library):
            job = metadata_backup.TaskBackupMetadata(set_dirty=queue)
            job.start(None)
            return job

    def queued(self):
        return sorted(key for key, in self.session.query(db.Metadata_Dirtied.book))

    def test_queue_and_export(self):
        self.second.parent.mkdir()
        for _ in range(2):
            self.assertEqual(self.task(queue=True).stat, STAT_FINISH_SUCCESS)
            self.assertEqual(self.queued(), [1, 2])
            self.assertFalse(self.first.exists())
            self.assertFalse(self.second.exists())
        self.assertEqual(self.task().stat, STAT_FINISH_SUCCESS)
        self.assertEqual(self.queued(), [])
        for key, path in enumerate((self.first, self.second), 1):
            tree = etree.parse(str(path))
            self.assertEqual(tree.findtext(".//dc:title", namespaces=metadata_backup.NSMAP), "Fixture & 書 %d" % key)
            self.assertEqual(tree.findtext(".//dc:identifier[@id='uuid_id']", namespaces=metadata_backup.NSMAP),
                             "uuid-%d" % key)
            self.assertEqual(tree.findtext(".//dc:subject", namespaces=metadata_backup.NSMAP), "Demo")

    def test_author_link_map(self):
        self.library.set_metadata_dirty(1)
        self.session.commit()
        self.assertEqual(self.task().stat, STAT_FINISH_SUCCESS)
        tree = etree.parse(str(self.first))
        author_map = tree.find(".//opf:meta[@name='calibre:author_link_map']", metadata_backup.NSMAP)
        self.assertEqual(json.loads(author_map.get("content")), {'Test "A" Jones': ""})

    def test_custom_columns(self):
        self.session.add_all([
            db.CustomColumns(id=1, label="pages", name="Pages", datatype="int", display="{}"),
            db.CustomColumns(id=2, label="topics", name="Topics", datatype="text", is_multiple=True, display="{}")
        ])
        self.library.set_metadata_dirty(1)
        self.session.commit()
        # CalibreDB generates mapped relationship objects at startup, not dicts.
        with patch.object(db.Books, "custom_column_1", [SimpleNamespace(value=42)], create=True), \
                patch.object(db.Books, "custom_column_2", [SimpleNamespace(value="A"), SimpleNamespace(value="B")],
                             create=True):
            job = self.task()
        self.assertEqual(job.stat, STAT_FINISH_SUCCESS, job.error)
        tree = etree.parse(str(self.first))
        for label, expected in (("pages", 42), ("topics", ["A", "B"])):
            data = tree.find(".//opf:meta[@name='calibre:user_metadata:#%s']" % label, metadata_backup.NSMAP)
            self.assertEqual(json.loads(data.get("content"))["#value#"], expected)

    def test_missing_folder_keeps_retry(self):
        self.task(queue=True)
        self.assertEqual(self.task().stat, STAT_FAIL)
        self.assertTrue(self.first.is_file())
        self.assertEqual(self.queued(), [2])
        self.assertFalse(self.second.parent.exists())
        self.second.parent.mkdir()
        self.assertEqual(self.task().stat, STAT_FINISH_SUCCESS)
        self.assertTrue(self.second.is_file())
        self.assertEqual(self.queued(), [])

    def test_missing_folder_does_not_block_next_book(self):
        self.library.set_metadata_dirty(2)
        self.library.set_metadata_dirty(1)
        self.session.commit()
        self.first.write_bytes(b"previous")
        self.first.chmod(0o640)
        self.assertEqual(self.task().stat, STAT_FAIL)
        self.assertEqual(self.queued(), [2])
        if os.name == "posix":
            self.assertEqual(self.first.stat().st_mode & 0o777, 0o640)
        self.assertEqual(etree.parse(str(self.first)).getroot().tag, metadata_backup.OPF + "package")

    def test_preserve_on_export_error(self):
        self.first.write_bytes(b"previous")
        self.library.set_metadata_dirty(1)
        self.session.commit()
        with patch.object(metadata_backup.etree, "ElementTree") as factory:
            factory.return_value.write.side_effect = OSError("synthetic write error")
            self.assertEqual(self.task().stat, STAT_FAIL)
        self.assertEqual(self.first.read_bytes(), b"previous")
        self.assertEqual(list(self.first.parent.iterdir()), [self.first])
        self.assertEqual(self.queued(), [1])

    def test_missing_book_is_discarded(self):
        self.library.set_metadata_dirty(99)
        self.session.commit()
        self.assertEqual(self.task().stat, STAT_FINISH_SUCCESS)
        self.assertEqual(self.queued(), [])

    def test_failure_before_any_books(self):
        with patch.object(self.session, "query", side_effect=RuntimeError("synthetic query error")):
            job = self.task()
        self.assertEqual(job.stat, STAT_FAIL)
        self.assertIn("synthetic query error", job.error)
