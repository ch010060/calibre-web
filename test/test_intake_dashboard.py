"""History and retry actions must not open the original books or start a job."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace

from flask import Flask
from flask_login import LoginManager

from cps import intake_dashboard as panel
from scripts.intake_status import worker_lock


class IntakeDashboardTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = self.root / 'app.db'
        self.app.touch()
        self.args = self.app, self.root, 'library'
        self.side = self.root / '.app.db.intake.db'
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.executescript("""
                CREATE TABLE library_id(uuid);
                INSERT INTO library_id VALUES ('library');
                CREATE TABLE books(id, uuid, title, timestamp);
                INSERT INTO books VALUES (1,'u','<title>','2025-02-02 12:00:00');
                INSERT INTO books VALUES (2,'v','Second','2025-02-02 12:00:00');
            """)
        self.batch = '2026-12-27T09:00:00+00:00'
        self.row = dict(batch=self.batch, kind='new', fmt='cbz', uuid='u', archive='ok',
                        size_status='ok', pages_status='ok', thumbnails='ok', cover='ok', index='ok',
                        vector='ok', processing=dict(tags='done', proposals=0, creator='unsigned', discovery='done'))

    def seed(self, **changes):
        self.row.update(changes)
        with closing(sqlite3.connect(self.side)) as db, db:
            db.executescript("""
                CREATE TABLE intake(library,book,signature,receipt);
                CREATE TABLE intake_history(library,batch,book,kind,receipt);
            """)
            db.execute("INSERT INTO intake_history VALUES ('library',?,1,'new',NULL)", (self.batch,))
            db.execute("INSERT INTO intake VALUES ('library',1,?,?)",
                       (json.dumps(dict(uuid='u', fmt='cbz')), json.dumps(self.row)))
            db.execute("INSERT INTO intake VALUES ('library',2,?,?)",
                       (json.dumps(dict(uuid='v', fmt='cbz')), json.dumps(dict(kind='baseline'))))

    def test_empty_and_baseline_not_counted_as_completed_imports(self):
        self.assertFalse(panel.report(*self.args)['batches'])
        self.assertFalse(self.side.exists())
        self.seed()
        with closing(sqlite3.connect(self.side)) as db:
            db.execute('DROP TABLE intake_history')
        data = panel.report(*self.args)
        self.assertTrue(data['baseline'])
        self.assertEqual(data['rows'][0]['state'], 'baseline')
        # The other book has a verified archive but predates the history table.
        self.assertEqual(data['meters']['archive'], (1, 1))
        self.assertRaises(ValueError, panel.report, self.app, self.root, 'different')

    def test_zero_proposals_unsigned_and_read_only(self):
        self.seed()
        stamp = self.side.stat().st_mtime_ns
        data = panel.report(*self.args)
        self.assertEqual(data['counts']['done'], 1)
        self.assertEqual(data['meters']['tags'], (1, 1))
        self.assertEqual(data['meters']['creator'], (0, 0))
        self.assertEqual(data['rows'][0]['title'], '<title>')
        self.assertFalse(data['retry'])
        self.assertEqual(self.side.stat().st_mtime_ns, stamp)

    def test_only_current_failure_can_be_queued_once(self):
        self.seed(archive='decode', bad_page=7)
        data = panel.report(*self.args)
        self.assertEqual(data['counts']['error'], 1)
        self.assertEqual(data['rows'][0]['bad_page'], 7)
        with worker_lock(self.app):
            self.assertRaises(BlockingIOError, panel.retry, *self.args, self.batch, 1, data['retry'])
        self.assertRaises(ValueError, panel.retry, *self.args, self.batch, 1, 'stale')
        self.assertRaises(ValueError, panel.retry, *self.args, self.batch, 2, data['retry'])
        self.assertEqual(panel.retry(*self.args, self.batch, 1, data['retry']), 1)
        self.assertRaises(ValueError, panel.retry, *self.args, self.batch, 1, data['retry'])
        with closing(sqlite3.connect(self.side)) as db:
            rows = [json.loads(r) for r, in db.execute("SELECT receipt FROM intake ORDER BY book")]
        self.assertEqual(rows, [dict(self.row, retry=True, retry_requested=True), dict(kind='baseline')])

    def test_reused_id_does_not_link_or_retry_old_failure(self):
        self.seed(archive='crc')
        token = panel.report(*self.args)['retry']
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute("UPDATE books SET uuid='other' WHERE id=1")
        data = panel.report(*self.args)
        self.assertEqual(data['counts']['removed'], 1)
        self.assertFalse(data['rows'][0]['title'])
        self.assertRaises(ValueError, panel.retry, *self.args, self.batch, None, token)

    def test_closed_batch_is_read_only_and_excluded_from_current_coverage(self):
        self.seed()
        with closing(sqlite3.connect(self.side)) as db, db:
            db.execute('UPDATE intake_history SET receipt=?',
                       (json.dumps(dict(self.row, history_end='replaced', archive='crc')),))
        data = panel.report(*self.args)
        self.assertEqual(data['counts']['replaced'], 1)
        self.assertEqual(data['meters']['archive'], (0, 0))
        self.assertFalse(data['retry'])

    def test_stages_do_not_recheck_archives_for_scheduled_processing(self):
        for tag, state in [('failed','error'), ('pending','waiting'), ('changed','review')]:
            row = dict(self.row, processing=dict(tags=tag, creator='ok', discovery='done'))
            self.assertEqual(panel.describe(row)['state'], state)
            self.assertFalse(panel.describe(row)['can_retry'])
        self.assertEqual(panel.describe(dict(self.row, pages_status='mismatch'))['state'], 'review')
        self.assertEqual(panel.describe(dict(self.row, vector='disabled'))['state'], 'waiting')
        manual = panel.describe(dict(self.row, vector='manual'))
        self.assertEqual(manual['state'], 'review')
        self.assertFalse(manual['can_retry'])

    def test_dashboard_escapes_titles_and_limits_retry_to_active_failures(self):
        from test_admin_dashboard import dashboard_page
        self.seed(archive='crc', bad_page=7)
        data = panel.report(*self.args)
        data.update(total=1, pages=1, page=1)
        html = dashboard_page(template='admin_intake.html', intake=data, enabled=True)
        self.assertIn('&lt;title&gt;', html)
        self.assertIn('第 7 頁', html)
        self.assertIn('CRC 錯誤', html)
        self.assertIn('name="book" value="1"', html)
        self.assertIn('name="csrf_token"', html)
        self.assertNotIn('name="book"', dashboard_page(template='admin_intake.html', intake=data, enabled=False))

    def test_empty_catalog_cannot_turn_a_batch_into_removed_books(self):
        self.seed(archive='crc')
        token = panel.report(*self.args)['retry']
        stamp = self.side.stat().st_mtime_ns
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute('DELETE FROM books')
        self.assertRaises(ValueError, panel.report, *self.args)
        self.assertRaises(ValueError, panel.retry, *self.args, self.batch, None, token)
        self.assertEqual(self.side.stat().st_mtime_ns, stamp)

    def test_unbatched_metadata_and_error_precedence(self):
        self.seed(kind='metadata', pages_status='unknown', index='missing')
        self.assertEqual(panel.report(*self.args)['rows'][0]['hint'], 'index')
        with closing(sqlite3.connect(self.side)) as db, db:
            db.execute('DELETE FROM intake_history')
        data = panel.report(*self.args)
        self.assertTrue(data['baseline'])
        self.assertEqual(len(data['rows']), 2)

    def test_admin_only_and_post_redirect(self):
        self.seed(archive='crc')
        from cps import cli_param
        with patch.object(cli_param, 'gd_path', str(self.root / 'gd.db'), create=True):
            from cps import admin
        app = Flask(__name__)
        from flask_babel import Babel
        Babel(app)
        app.testing = True
        app.secret_key = 'test'
        login = LoginManager(app)

        @login.request_loader
        def account(request):
            return SimpleNamespace(is_authenticated=True, role_admin=lambda: 'Admin' in request.headers)

        app.add_url_rule('/intake', 'admin.intake_dashboard', admin.intake_dashboard, methods=['GET', 'POST'])
        client = app.test_client()
        for method in (client.get, client.post):
            self.assertEqual(method('/intake').status_code, 403)
        cfg = SimpleNamespace(config_calibre_dir=self.root, config_calibre_uuid='library',
                              config_use_google_drive=False, schedule_daily_paused=False,
                              schedule_auto_maintenance=True)
        token = panel.report(*self.args)['retry']
        with patch.object(admin, 'config', cfg), patch.object(admin.ub, 'app_DB_path', self.app, create=True):
            headers = {'Admin':'1'}
            data = dict(batch=self.batch, token=token, book='bad')
            self.assertEqual(client.post('/intake', headers=headers, data=data).status_code, 400)
            data['book'] = 'all'
            self.assertEqual(client.post('/intake', headers=headers, data=data).status_code, 303)
            self.assertTrue(panel.report(*self.args)['rows'][0]['retry_requested'])
