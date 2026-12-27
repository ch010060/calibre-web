"""Daily registration against disposable catalogues, without network or Swift."""
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts import creator_maintenance as jobs
from scripts.creator_discovery import discover
from scripts.creator_registration import register


class RegistrationTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.catalog = self.root / 'creators.v2.db'
        self.state = self.root / 'discovery.db'
        self.edits = self.root / 'edits.db'
        self.db = sqlite3.connect(self.root / 'metadata.db')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE books(id,uuid,path);
            CREATE TABLE authors(id PRIMARY KEY,name);
            CREATE TABLE books_authors_link(book,author);
            CREATE TABLE data(book,format,name);
            CREATE TABLE tags(id,name);
            CREATE TABLE books_tags_link(book,tag);
            CREATE TABLE publishers(id,name);
            CREATE TABLE books_publishers_link(book,publisher);
            INSERT INTO books VALUES(1,'1','');
            INSERT INTO authors VALUES(1,'User');
            INSERT INTO books_authors_link VALUES(1,1);
        """)
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.executescript("""PRAGMA user_version=1;
                CREATE TABLE directory(key PRIMARY KEY,value);
                CREATE TABLE photos(hash PRIMARY KEY,mime,image);""")
            author = dict(name='User', kind='作者', aliases=['Old'], ids=[1,2], image='', books=[1],
                          related=[], urls=[], primary=[['X','https://x.com/original']])
            circle = dict(name='Circle', kind='社團', aliases=['別名'], books=[], related=[], primary=[], urls=[])
            data = dict(profiles={'a1': author, 'g1': circle}, original={'1':'a1','2':'a1'},
                        books={'1': dict(uuid='1', credits=[['a1','Curated']], circles=[])})
            db.executemany("INSERT INTO directory VALUES (?,?)", [(k,json.dumps(v)) for k,v in data.items()])
        with closing(sqlite3.connect(self.edits)) as db, db:
            db.executescript("""CREATE TABLE edits(key,aliases,face,banner,revision);
                INSERT INTO edits VALUES('a1','["Alias"]',x'11',x'22',4);""")
        discover(self.catalog, self.root, self.state)

    def add(self, book, authors, tags=(), publisher=None):
        with self.db:
            self.db.execute("INSERT INTO books VALUES(?,?,'')", (book,str(book)))
            for aid, name in authors:
                self.db.execute("INSERT OR IGNORE INTO authors VALUES(?,?)", (aid,name))
                self.db.execute("INSERT INTO books_authors_link VALUES(?,?)", (book,aid))
            for i, tag in enumerate(tags):
                self.db.execute("INSERT INTO tags VALUES(?,?)", (book*10+i,tag))
                self.db.execute("INSERT INTO books_tags_link VALUES(?,?)", (book,book*10+i))
            if publisher:
                self.db.execute("INSERT INTO publishers VALUES(?,?)", (book,publisher))
                self.db.execute("INSERT INTO books_publishers_link VALUES(?,?)", (book,book))

    def read(self):
        with closing(sqlite3.connect(self.catalog)) as db:
            return {k:json.loads(v) for k,v in db.execute('SELECT key,value FROM directory')}

    def sync(self, guard=lambda: None):
        return register(self.catalog, self.root, self.edits, self.state, guard=guard)

    def test_daily_alias_manual_and_circle_membership_replay(self):
        before = self.edits.read_bytes()
        self.add(2, [(2,'Previous'),(3,'Alias')], ['分類:同人誌'], '別名')
        self.add(3, [(4,'Artist')], ['社團:Circle'])
        self.add(4, [(5,'Unknown')], publisher='Circle')
        with patch.object(jobs, 'refresh_sources', return_value={}):
            result = jobs.run_daily(self.catalog,self.root,self.edits,self.state,guard=lambda: None)
        self.assertEqual(result['registration']['books'], 3)
        data = self.read()
        people = data['profiles']
        self.assertEqual(data['books']['1']['credits'], [['a1','Curated']])
        self.assertEqual(data['books']['2']['credits'], [['a1','Previous']])
        self.assertEqual(data['original']['3'], 'a1')
        self.assertEqual(people['a1']['aliases'], ['Old'])
        self.assertEqual(people['a1']['books'], [1,2])
        self.assertEqual(people['g1']['books'], [2,3])
        self.assertEqual(set(people['g1']['related']), {'a1','a4'})
        self.assertEqual(people['a4']['related'], ['g1'])
        self.assertEqual(data['books']['4']['credits'], [])
        self.assertTrue(data['books']['4']['single_credit'])
        self.assertEqual(data['books']['4']['circles'], [])
        self.assertEqual(set(people), {'a1','a4','g1'})
        stamp = self.catalog.stat().st_mtime_ns
        self.assertEqual(self.sync()['books'], 0)
        self.assertEqual(self.catalog.stat().st_mtime_ns, stamp)
        self.assertEqual(self.edits.read_bytes(), before)

    def test_namesake_account_conflict_dismissed_pair_and_new_circle(self):
        self.add(2, [(3,'Alias')], ['分類:同人誌'], 'Studio')
        self.add(3, [(4,'User')], ['社團:Ｓｔｕｄｉｏ'])
        self.add(4, [(5,'Alias')], ['分類:同人誌'], 'Publisher')
        self.db.execute("INSERT INTO data VALUES(2,'CBZ','test')")
        self.db.commit()
        (self.root/'test.cbz').touch()
        jobs.ignore_pair(self.state,'a1','a5')
        with patch('scripts.creator_discovery._ocr', return_value={'1':[['社團：Studio','X @different'],[]]}):
            discover(self.catalog,self.root,self.state,edits=self.edits)
        self.sync()
        data = self.read()
        for i in (3,4,5):
            self.assertEqual(data['original'][str(i)], 'a'+str(i))
        group, = data['books']['2']['circles']
        self.assertEqual(data['profiles'][group]['books'], [2,3])
        self.assertEqual(data['books']['4']['circles'], [])
        self.assertNotIn('a1', data['profiles'][group]['related'])

    def test_later_circle_evidence_applies_to_same_batch(self):
        self.add(2, [(3, 'First')], ['分類:同人誌'], 'Studio')
        self.add(3, [(4, 'Second')], ['社團:Ｓｔｕｄｉｏ'])
        self.assertEqual(self.sync()['circles'], 1)
        self.assertEqual(self.sync()['books'], 0)
        data = self.read()
        group, = data['books']['2']['circles']
        self.assertEqual(data['profiles'][group]['books'], [2, 3])

    def test_failed_guard_never_partially_links_a_book(self):
        self.add(5, [(5,'New')], ['社團:New'])
        discover(self.catalog,self.root,self.state)
        before = self.read()
        def fail():
            raise RuntimeError('changed')
        with self.assertRaises(RuntimeError):
            self.sync(fail)
        self.assertEqual(self.read(), before)
        self.assertEqual(self.sync()['books'], 1)

    def test_backlog_drains_without_repeating_and_reader_pauses_scans(self):
        for book in range(2,173):
            self.add(book, [(1,'User')])
        app = self.root/'app.db'
        with closing(sqlite3.connect(app)) as db, db:
            db.execute('CREATE TABLE comic_history(updated_at)')
            db.execute("INSERT INTO comic_history VALUES(datetime('now'))")
        with patch.object(jobs, 'refresh_sources', return_value={}):
            result = jobs.run_daily(self.catalog, self.root, self.edits, self.state, str(app), guard=lambda: None)
        self.assertEqual(result['discovery']['paused'], 'reading')
        self.assertEqual(result['registration']['books'], 171)
        checked = [discover(self.catalog, self.root, self.state, limit=None)['checked'] for _ in range(4)]
        self.assertEqual(checked, [91,50,30,0])
        self.assertEqual(self.sync()['books'], 0)

    def test_busy_reader_does_not_block_catalogue_or_create_a_false_failure(self):
        from scripts import intake_status
        self.add(2, [(3, 'New')], ['社團:New circle'])
        with patch.object(intake_status, '_activity', {}), patch.object(jobs, 'refresh_sources', return_value={}):
            intake_status.note_activity('reading')
            result = jobs.run_daily(self.catalog, self.root, self.edits, self.state, guard=lambda: None)
        self.assertEqual(result['registration']['books'], 1)
        self.assertEqual(result['discovery']['paused'], 'reading')
        self.assertEqual(result['discovery']['queued'], 1)
        self.assertEqual(result['discovery']['failed'], 0)
        self.assertEqual(result['sources'], {'paused': 'reading'})

    def test_slow_scans_leave_time_for_registration(self):
        for book in range(2, 6):
            self.add(book, [(1, 'User')])
            self.db.execute("INSERT INTO data VALUES(?,'CBZ','file')", (book,))
        self.db.commit()
        (self.root / 'file.cbz').touch()
        with patch.object(jobs.time, 'monotonic', return_value=0) as clock, \
                patch.object(jobs, 'refresh_sources', return_value={}):
            def slow_scan(path):
                clock.return_value += 30
                return {}
            with patch('scripts.creator_discovery._ocr', side_effect=slow_scan):
                result = jobs.run_daily(self.catalog, self.root, self.edits, self.state, guard=lambda: None)
        self.assertEqual(result['registration']['books'], 4)
        self.assertEqual(result['discovery']['paused'], 'time')
        self.assertEqual(result['discovery']['queued'], 1)

    def test_registration_is_atomic_on_library_change_during_commit(self):
        self.add(2, [(2,'Alias')])
        discover(self.catalog,self.root,self.state)
        before = self.read()
        guard = Mock(side_effect=[None, RuntimeError('changed')])
        with self.assertRaises(RuntimeError):
            self.sync(guard)
        self.assertEqual(self.read(), before)

    def test_namesake_suggestion_survives_registration_until_ignored(self):
        self.add(2, [(3, 'User')])
        discover(self.catalog, self.root, self.state)
        self.sync()
        discover(self.catalog, self.root, self.state)
        self.assertEqual(jobs.merge_counts(self.state, self.edits)['pairs'], 1)
        jobs.ignore_pair(self.state, 'a1', 'a3')
        discover(self.catalog, self.root, self.state, rescan=[2])
        self.assertEqual(jobs.merge_counts(self.state, self.edits)['pairs'], 0)
        self.assertEqual(self.read()['original']['3'], 'a3')

    def test_no_publisher_requires_matching_circle_and_member(self):
        for i, aid in [(2, 1), (3, 3), (4, 4)]:
            self.add(i, [(aid, 'Alias' if aid == 4 else 'Another')], ['分類:同人誌'])
            self.db.execute("INSERT INTO data VALUES(?,'CBZ','file')", (i,))
        self.db.commit()
        (self.root / 'file.cbz').touch()
        with closing(sqlite3.connect(self.catalog)) as db, db:
            people = self.read()['profiles']
            people['g1']['related'] = ['a1']
            db.execute("UPDATE directory SET value=? WHERE key='profiles'", (json.dumps(people),))
        with patch('scripts.creator_discovery._ocr', return_value={'1': [['社團：別名'], []]}):
            discover(self.catalog, self.root, self.state)
        self.sync()
        books = self.read()['books']
        self.assertEqual(books['2']['circles'], ['g1'])
        self.assertEqual(books['3']['circles'], [])
        self.assertEqual(books['4']['circles'], ['g1'])
        discover(self.catalog, self.root, self.state, edits=self.edits)
        self.assertEqual(self.sync()['books'], 0)
        with patch('scripts.creator_discovery._ocr', side_effect=ValueError):
            retry = discover(self.catalog, self.root, self.state, edits=self.edits, rescan=[4])
        self.assertEqual(retry['failed'], 1)
        self.assertEqual(self.sync()['books'], 0)

    def test_generated_membership_cannot_corroborate_itself(self):
        self.add(2, [(3, 'Other')], ['社團:Circle'])
        self.add(3, [(3, 'Other')], ['分類:同人誌'])
        self.db.execute("INSERT INTO data VALUES(3,'CBZ','file')")
        self.db.commit()
        (self.root / 'file.cbz').touch()
        with patch('scripts.creator_discovery._ocr', return_value={'1': [['社團：別名'], []]}):
            discover(self.catalog, self.root, self.state)
        self.sync()
        self.assertEqual(self.sync()['books'], 0)
        with self.db:
            self.db.execute("DELETE FROM books WHERE id=2")
        self.sync()
        self.assertEqual(self.read()['profiles']['g1']['related'], [])

    def test_alias_waits_for_all_works_to_resolve_conflicting_accounts(self):
        for i in (2, 3):
            self.add(i, [(3, 'Alias')])
        self.db.execute("INSERT INTO data VALUES(2,'CBZ','test')")
        self.db.commit()
        (self.root/'test.cbz').touch()
        discover(self.catalog, self.root, self.state, limit=1)
        self.assertEqual(self.sync()['deferred'], 2)
        with patch('scripts.creator_discovery._ocr', return_value={'1': [['X @different'], []]}):
            discover(self.catalog, self.root, self.state)
        self.assertEqual(self.sync()['authors'], 1)
        self.assertEqual(self.read()['profiles']['a3']['books'], [2, 3])

    def test_correction_and_removal_only_retire_generated_links(self):
        self.add(2, [(3, 'Other')], ['社團:Circle'])
        self.add(3, [(3, 'Other')], ['社團:Circle'])
        discover(self.catalog, self.root, self.state)
        self.sync()
        with self.db:
            self.db.execute('UPDATE books_authors_link SET author=1 WHERE book=2')
        discover(self.catalog, self.root, self.state)
        self.sync()
        self.assertEqual(set(self.read()['profiles']['g1']['related']), {'a1','a3'})
        with self.db:
            self.db.execute('DELETE FROM books WHERE id=3')
        discover(self.catalog, self.root, self.state)
        self.sync()
        data = self.read()
        self.assertNotIn('3', data['books'])
        self.assertEqual(data['profiles']['g1']['related'], ['a1'])
        self.assertEqual(data['profiles']['a3']['related'], [])
        self.assertEqual(data['profiles']['a3']['books'], [])
        self.assertEqual(self.sync()['books'], 0)

    def test_reused_book_id_replaces_only_the_previous_work(self):
        self.add(2, [(3, 'Anchor')])
        self.sync()
        before = self.edits.read_bytes()
        with self.db:
            self.db.execute("UPDATE books SET uuid='replacement' WHERE id=1")
            self.db.execute("UPDATE books_authors_link SET author=3 WHERE book=1")
        self.assertEqual(self.sync()['books'], 1)
        data = self.read()
        self.assertEqual(data['books']['1']['uuid'], 'replacement')
        self.assertEqual(data['profiles']['a1']['books'], [])
        self.assertEqual(sorted(data['profiles']['a3']['books']), [1, 2])
        self.assertEqual(self.sync()['books'], 0)
        self.assertEqual(self.edits.read_bytes(), before)

    def test_unrelated_library_cannot_populate_current_directory(self):
        self.add(2, [(3,'Other')])
        self.db.execute("UPDATE books SET uuid='wrong' WHERE id=1")
        self.db.commit()
        before = self.read()
        with self.assertRaises(ValueError):
            self.sync()
        self.assertEqual(self.read(), before)

    def test_reversible_merge_keeps_original_new_book_credit(self):
        from cps.creator_merges import overlay
        self.add(2, [(3,'Other')])
        discover(self.catalog, self.root, self.state)
        self.sync()
        with closing(sqlite3.connect(self.edits)) as db, db:
            db.execute("CREATE TABLE creator_merges(alias,canonical,operation,created)")
            db.execute("INSERT INTO creator_merges VALUES ('a3','a1','operation','today')")
        self.add(3, [(3,'Other')])
        discover(self.catalog, self.root, self.state)
        self.sync()
        with closing(sqlite3.connect(self.edits)) as db:
            merged = overlay(db, self.read())
        self.assertEqual(merged['profiles']['a1']['books'], [1,2,3])
        self.assertEqual(merged['books']['3']['credits'], [['a1','Other']])
        self.assertEqual(self.read()['books']['3']['credits'], [['a3','Other']])
        self.assertEqual(self.read()['profiles']['a3']['books'], [2,3])
