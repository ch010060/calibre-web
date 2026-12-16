"""Worker progress checks with in-memory fakes and no network or library access."""
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import cps
from cps.services.worker import STAT_ENDED

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, 'gd_path', mapping.name, create=True):
    from cps.tasks import convert, mail, metadata_backup, thumbnail


class TaskProgressTest(TestCase):
    @patch.object(thumbnail, "config", SimpleNamespace(config_content_thumbs_enabled=True))
    @patch.object(thumbnail.fs, "FileSystem", Mock())
    @patch.object(thumbnail, "source_revision", Mock(return_value=(1,)))
    @patch.object(thumbnail, "read_cached_page_count", Mock(return_value=3))
    @patch.object(thumbnail, "existing_content_cache", Mock(return_value=(None, None, "hit")))
    @patch.object(thumbnail, "isolate_surplus_pages", Mock())
    def test_content_reports_pages_without_counting_unfinished_books(self):
        task = thumbnail.TaskGenerateContentThumbnails()
        task.get_books_with_comic_archives = Mock(return_value=[SimpleNamespace(id=1)])
        task._first_reader_archive = Mock(return_value=("demo.cbz", "cbz"))
        task._open_archive = Mock(return_value=(["1.avif", "2.avif", "3.avif"], Mock(), Mock()))
        with patch.object(thumbnail, "report", wraps=thumbnail.report) as progress:
            task.start(None)
        self.assertEqual(task.state, "done")
        progress.assert_any_call("pages", 0, 1, "books", page=1, pages=3, generated=0, skipped=1, failed=0)
        snapshot = task.tracker.snapshot(False)
        self.assertEqual(snapshot["done"], 1)
        self.assertEqual(snapshot["counts"]["skipped"], 3)

    @patch.object(thumbnail, "config", SimpleNamespace(config_content_thumbs_enabled=True))
    @patch.object(thumbnail.fs, "FileSystem", Mock())
    def test_stop_during_book(self):
        task = thumbnail.TaskGenerateContentThumbnails()
        task.get_books_with_comic_archives = Mock(return_value=[SimpleNamespace(id=1)])

        def stop(book):
            task.stat = STAT_ENDED
            return 1, 0, 0

        task.create_book_content_thumbnails = stop
        task.start(None)
        self.assertEqual(task.state, "stopped")
        self.assertEqual(task.progress, 0)
        self.assertEqual(task.tracker.snapshot(False)["done"], 0)

    @patch.object(thumbnail, "use_IM", True)
    @patch.object(thumbnail.fs, "FileSystem", Mock())
    @patch.object(thumbnail.db, "CalibreDB", Mock())
    @patch.object(thumbnail.ub, "get_new_session_instance", Mock(side_effect=Mock))
    def test_series_failure_is_not_overwritten_by_success(self):
        for failures, expected in [(1, "partial"), (3, "failed")]:
            with self.subTest(failures=failures):
                task = thumbnail.TaskGenerateSeriesThumbnails()
                task.get_series_with_four_plus_books = Mock(return_value=[SimpleNamespace(id=1)])
                task.get_series_thumbnails = Mock(return_value=[])
                task.get_series_books = Mock(return_value=[])
                task.generate_series_thumbnail = Mock(side_effect=[OSError()] * failures + [None] * (3 - failures))
                task.start(None)
                self.assertEqual(task.state, expected)
                self.assertEqual(task.tracker.snapshot(False)["counts"],
                                 dict(failed=failures, generated=3 - failures, skipped=0))
                self.assertEqual(task.app_db_session.rollback.call_count, failures)
                task.app_db_session.remove.assert_called_once()

    @patch.object(thumbnail.fs, "FileSystem")
    @patch.object(thumbnail.ub, "get_new_session_instance")
    def test_cover_cleanup_continues_after_one_failure(self, session, filesystem):
        task = thumbnail.TaskClearCoverThumbnailCache(1)
        task.get_thumbnails_for_book = Mock(return_value=[SimpleNamespace(id=i, filename=str(i)) for i in (1, 2)])
        filesystem.return_value.delete_cache_file.side_effect = [OSError(), None]
        task.start(None)
        self.assertEqual(task.state, "partial")
        self.assertEqual(task.tracker.snapshot(False)["counts"], dict(removed=1, failed=1))
        session.return_value.rollback.assert_called_once()
        session.return_value.commit.assert_called_once()

    def test_smtp_reports_only_transmitted_body_bytes(self):
        client = mail.Email(local_hostname="test.invalid")
        client.sock = Mock()
        client.getreply = Mock(side_effect=[(354, b"go"), (250, b"ok")])
        self.assertEqual(client.getTransferStatus(), 0)
        body = b"x" * (mail.CHUNKSIZE + 4)
        wire = body + b"\r\n.\r\n"
        with patch.object(mail, "report") as progress:
            client.data(body)
            client.send("quit\r\n")
        self.assertEqual(client.sock.sendall.call_args_list, [
            call(b"data\r\n"), call(wire[:mail.CHUNKSIZE]), call(wire[mail.CHUNKSIZE:]), call(b"quit\r\n")
        ])
        self.assertEqual(progress.call_args_list, [
            call("mail_send", 0, len(wire), "bytes"),
            call("mail_send", mail.CHUNKSIZE, len(wire), "bytes"),
            call("mail_send", len(wire), len(wire), "bytes"), call("mail_wait")
        ])
        self.assertEqual(client.getTransferStatus(), 1)

    def test_smtp_broken_socket_does_not_count_failed_chunk(self):
        client = mail.Email(local_hostname="test.invalid")
        client.sock = Mock()
        client.sock.sendall.side_effect = [None, None, OSError()]
        client.getreply = Mock(return_value=(354, b"go"))
        with self.assertRaises(mail.smtplib.SMTPServerDisconnected):
            client.data(b"x" * (mail.CHUNKSIZE + 4))
        self.assertEqual(client.progress, mail.CHUNKSIZE)
        self.assertLess(client.getTransferStatus(), 1)

    def test_missing_attachment_stops_before_sending(self):
        settings = dict(mail_from="from@example.invalid", mail_server_type=0)
        task = mail.TaskEmail("test", "", "missing.epub", settings, "to@example.invalid", "", "message")
        task._get_attachment = Mock(return_value=None)
        task.send_standard_email = Mock()
        task.start(None)
        task.send_standard_email.assert_not_called()
        self.assertEqual(task.error, "Attachment not found")

    @patch.object(convert, "config", SimpleNamespace(config_converterpath="fixture", config_calibre=""))
    @patch.object(convert, "process_open")
    def test_calibre_percent(self, process_open):
        process = process_open.return_value
        process.poll.side_effect = [None, None, None, 0]
        process.stdout.readline.side_effect = [b"37.5% converting", b"109% noisy", b"object width 80%"]
        process.stderr.readlines.return_value = []
        process.returncode = 0
        task = convert.TaskConvert("demo", 1, "", {}, None)
        with patch.object(convert, "report") as progress:
            self.assertEqual(task._convert_calibre("demo", ".epub", ".pdf"), (0, ""))
        self.assertEqual(task.progress, .37)
        progress.assert_called_once_with("convert", 37, 100, "percent")

    @patch.object(metadata_backup.db, "CalibreDB")
    def test_metadata_mark(self, database):
        database.return_value.session.query.return_value.all.return_value = [
            SimpleNamespace(id=1), SimpleNamespace(id=2)
        ]
        task = metadata_backup.TaskBackupMetadata(set_dirty=True)
        with patch.object(metadata_backup, "report", wraps=metadata_backup.report) as progress:
            task.start(None)
        progress.assert_any_call("metadata_mark", 1, 2, "books")
        self.assertEqual(task.state, "done")
        self.assertEqual(task.tracker.snapshot(False)["done"], 2)
