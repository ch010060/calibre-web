"""Offline discovery tests. No Swift, network, or actual library needed."""
import json
import sqlite3
import unittest
import zipfile
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from scripts import creator_discovery as discovery


class CreatorDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.library = self.root / 'library'
        self.library.mkdir()
        self.metadata = self.library / 'metadata.db'
        self.catalog = self.root / 'catalog.db'
        self.state = self.root / 'state.db'
        with closing(sqlite3.connect(self.metadata)) as db, db:
            db.executescript("""
                CREATE TABLE books(id INTEGER, uuid TEXT, path TEXT);
                CREATE TABLE authors(id INTEGER, name TEXT);
                CREATE TABLE books_authors_link(book INTEGER, author INTEGER);
                CREATE TABLE data(book INTEGER, name TEXT, format TEXT);
                INSERT INTO books VALUES(1,'first','.');
                INSERT INTO authors VALUES(1,'One'),(2,'Two'),(3,'Three');
                INSERT INTO books_authors_link VALUES(1,1);
                INSERT INTO data VALUES(1,'first','CBZ');
            """)
        self.archive = self.library / 'first.cbz'
        self.archive.touch()
        directory = dict(
            original={'1': 'a1', '2': 'a2'},
            books={'1': {'uuid': 'first'}},
            profiles={
                'a1': dict(kind='作者', name='One', aliases=['Original'], primary=[]),
                'a2': dict(kind='作者', name='Two', aliases=[], primary=[
                    ['Pixiv', 'https://www.pixiv.net/users/123']]),
                'c1': dict(kind='社團', name='Three', aliases=[], primary=[]),
            })
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute('CREATE TABLE directory(key TEXT PRIMARY KEY, value TEXT)')
            db.executemany('INSERT INTO directory VALUES(?,?)', [(k, json.dumps(v)) for k, v in directory.items()])

    def scan(self, **options):
        return discovery.discover(self.catalog, self.library, self.state, **options)

    def test_empty_queue_and_merge_only_edits_do_not_rewrite_state(self):
        edits = self.root / 'edits.db'
        with closing(sqlite3.connect(edits)) as db:
            db.execute('CREATE TABLE creator_merges(alias TEXT PRIMARY KEY, canonical TEXT)')
        self.scan()
        with closing(sqlite3.connect(self.state)) as db:
            db.execute('CREATE TABLE rescan_requests(book INTEGER PRIMARY KEY, uuid TEXT)')
            version = db.execute('PRAGMA data_version').fetchone()
            self.assertEqual(self.scan(edits=edits)['checked'], 0)
            self.assertEqual(db.execute('PRAGMA data_version').fetchone(), version)

    def rows(self, query):
        with closing(sqlite3.connect(self.state)) as db, db:
            return db.execute(query).fetchall()

    def update(self, sql):
        with closing(sqlite3.connect(self.metadata)) as db, db:
            db.executescript(sql)

    @patch.object(discovery, '_ocr')
    def test_baseline_rescan_evidence_and_suppression(self, ocr):
        ocr.return_value = {'7': [['筆名：Original', '作者：別名', '社團：Two', '推特 @ABC', 'x.com/abc',
                                   '校對 Twitter @skip'], ['https://www.pixiv.net/users/123']]}
        originals = [p.read_bytes() for p in (self.metadata, self.catalog)]
        self.assertEqual(1, self.scan()['bootstrapped'])
        ocr.assert_not_called()
        self.assertEqual(self.scan(rescan=(1,))['candidates'], 5)
        rows = self.rows("SELECT key,kind,value,evidence FROM discovery_candidates")
        self.assertEqual({('a1', 'alias', '別名'), ('a1', 'circle', 'Two'), ('a1', 'account', 'https://x.com/abc'),
                          ('a1', 'account', 'https://www.pixiv.net/users/123'), ('a1', 'merge', 'a2')},
                         {(k, t, v) for k, t, v, _ in rows})
        proof = next(json.loads(p) for _, t, _, p in rows if t == 'merge')
        self.assertEqual(('qr', 7, 'account'), (proof['source'], proof['page'], proof['role']))
        self.rows("CREATE TABLE ignored_pairs(left_key TEXT,right_key TEXT)")
        self.rows("INSERT INTO ignored_pairs VALUES('a1','a2')")
        self.assertEqual(0, self.scan()['checked'])
        ocr.assert_called_once_with(self.archive)
        self.assertEqual([], self.rows("SELECT value FROM discovery_candidates WHERE kind='merge'"))
        self.assertEqual(4, self.scan(rescan=(1,))['candidates'])
        self.assertEqual(originals, [p.read_bytes() for p in (self.metadata, self.catalog)])

    @patch.object(discovery, '_ocr', return_value={'2': [['Twitter: @shared'], []]})
    def test_new_author_rename_coauthors_and_deletion(self, ocr):
        self.scan()
        self.update("""
            INSERT INTO books VALUES(2,'other','.');
            INSERT INTO books_authors_link VALUES(2,3),(1,2);
            UPDATE authors SET name='New' WHERE id=1;
        """)
        self.assertEqual(1, self.scan(limit=1)['queued'])
        ocr.assert_not_called()
        self.assertEqual(0, self.scan()['queued'])
        self.assertEqual({('a3', 'new_author', 'Three'), ('a1', 'rename', 'New'),
                          ('', 'account', 'https://x.com/shared')},
                         set(self.rows('SELECT key,kind,value FROM discovery_candidates')))
        self.update("DELETE FROM books WHERE id=1")
        self.assertEqual(1, self.scan()['removed'])
        self.assertEqual([], self.rows("SELECT value FROM discovery_candidates WHERE book=1"))
        self.update("UPDATE books SET uuid='changed' WHERE id=2")
        self.assertEqual(1, self.scan()['checked'])

    @patch.object(discovery, '_ocr', return_value={})
    def test_cancel_after_ocr_then_resume(self, ocr):
        def guard():
            if ocr.called:
                raise TimeoutError()
        with self.assertRaises(TimeoutError):
            self.scan(rescan=(1,), guard=guard)
        self.assertEqual([('queued',)], self.rows('SELECT status FROM discovery_books'))
        self.assertEqual(1, self.scan()['checked'])
        self.assertEqual(0, self.scan()['checked'])

    @patch.object(discovery, '_ocr', return_value={})
    def test_archive_outside_library_defers_until_fixed(self, ocr):
        self.update("UPDATE books SET path='..'")
        self.assertEqual(1, self.scan(rescan=(1,))['failed'])
        self.assertEqual(0, self.scan()['checked'])
        ocr.assert_not_called()
        self.update("UPDATE books SET path='.'")
        self.assertEqual(1, self.scan()['checked'])
        ocr.assert_called_once_with(self.archive)
        for path in (self.metadata, self.catalog):
            with self.assertRaises(ValueError):
                discovery.discover(self.catalog, self.library, path)

    def test_slow_stdin_consumer_receives_all_images(self):
        import subprocess
        import sys
        launch = subprocess.Popen

        def delayed_reader(command, **kwargs):
            code = ('import sys,json,time; time.sleep(.25); '
                    'print(json.dumps(len(json.load(sys.stdin)["1"])))')
            return launch([sys.executable, '-c', code], **kwargs)

        with patch.object(subprocess, 'Popen', side_effect=delayed_reader), \
                patch.object(discovery, 'OCR_TIMEOUT', 4):
            self.assertEqual(discovery._vision({'1': 'a' * 2000000}), 2000000)

    def test_foreground_interrupt_keeps_pending_work_and_retries_once(self):
        from scripts import intake_status, creator_maintenance
        import subprocess
        from threading import Event
        stopped = Event()
        jpg = BytesIO()
        Image.new('RGB', (40, 40), 'white').save(jpg, 'JPEG')
        with zipfile.ZipFile(self.archive, 'w') as book:
            book.writestr('1.jpg', jpg.getvalue())

        def busy(*args, **kwargs):
            intake_status.note_activity('search')
            stopped.wait(2)
            return '', ''

        with patch.object(intake_status, '_activity', {}), patch.object(subprocess, 'Popen') as spawn:
            process = spawn.return_value
            process.communicate.side_effect = busy
            process.kill.side_effect = stopped.set
            result = self.scan(rescan=(1,))
            self.assertEqual((result['paused'], result['failed'], result['queued']), ('search', 0, 1))
            process.kill.assert_called_once()
            process.__exit__.assert_called_once()
            intake_status.note_activity('reading')
            self.assertEqual(creator_maintenance._pause(None, float('inf')), 'reading')
        with patch.object(discovery, '_ocr', return_value={}) as ocr:
            self.assertEqual(self.scan()['checked'], 1)
            self.assertEqual(self.scan()['checked'], 0)
            ocr.assert_called_once()

    @patch('subprocess.Popen')
    def test_bounded_colophon_pages(self, run):
        run.return_value.communicate.return_value = ('{}', '')
        run.return_value.returncode = 0
        jpg = BytesIO()
        Image.new('RGB', (40, 40), 'white').save(jpg, 'JPEG')
        with zipfile.ZipFile(self.archive, 'w') as book:
            for n in range(12):
                book.writestr('%s.jpg' % n, jpg.getvalue())
            book.writestr('__MACOSX/1.jpg', jpg.getvalue())
        self.assertEqual(0, self.scan(rescan=(1,))['failed'])
        payload = run.return_value.communicate.call_args.args[0]
        self.assertEqual({'2', '9', '10', '11', '12'}, set(json.loads(payload)))
        self.assertEqual(30, discovery.OCR_TIMEOUT)

    @patch.object(discovery, '_ocr', return_value={'7': [['作者：Two', '筆名：Pen'], []]})
    def test_reconcile_manual_aliases_and_merged_credits_without_ocr(self, ocr):
        edits = self.root / 'edits.db'
        self.assertEqual(self.scan(rescan=(1,), edits=edits)['candidates'], 3)
        with closing(sqlite3.connect(edits)) as db, db:
            db.execute('CREATE TABLE edits(key TEXT, aliases TEXT)')
            db.execute("INSERT INTO edits VALUES('a1',?)", (json.dumps(['Pen']),))
        self.assertEqual(self.scan(edits=edits)['checked'], 0)
        self.assertEqual(self.rows("SELECT value FROM discovery_candidates WHERE kind='alias'"), [('Two',)])
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("UPDATE directory SET value=? WHERE key='original'", (json.dumps({'1':'a2','2':'a2'}),))
        self.assertEqual(self.scan(edits=edits)['checked'], 0)
        self.assertEqual(self.rows('SELECT * FROM discovery_candidates'), [])
        ocr.assert_called_once()

    def test_social_host_boundaries(self):
        for line in ('x.com/intent', 'https://example.com/twitter.com/user',
                     'fake.pixiv.net/users/99', 'www.fanbox.cc', 'pixiv.net/users/23xx'):
            self.assertEqual([], list(discovery._contacts(line)))
        for site in ('https://fan.fanbox.cc/', 'https://www.plurk.com/test', 'https://www.pixiv.net/users/1'):
            self.assertEqual([site], list(discovery._contacts(site)))

    @patch.object(discovery, '_ocr')
    def test_failed_explicit_retry_preserves_only_same_archive_evidence(self, ocr):
        ocr.side_effect = [{'1': [['Twitter: @author'], []]}, OSError(), OSError()]
        self.assertEqual(1, self.scan(rescan=(1,))['candidates'])
        self.assertEqual(1, self.scan(rescan=(1,))['failed'])
        self.assertEqual([('account',)], self.rows('SELECT kind FROM discovery_candidates'))
        self.archive.write_bytes(b'new archive')
        self.assertEqual(1, self.scan()['failed'])
        self.assertEqual([], self.rows('SELECT kind FROM discovery_candidates'))
