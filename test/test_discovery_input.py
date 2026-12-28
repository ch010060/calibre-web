"""Offline comic identity validation and live, per-request access checks."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts.discovery_cache import refresh
from scripts.discovery_input import for_reader, load_books, user_scope


class DiscoveryInputTest(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.files = [Path(root.name) / name for name in ('metadata.db', 'app.db', 'directory.db', 'edits.db')]
        with closing(sqlite3.connect(self.files[0])) as db:
            db.executescript("""
                CREATE TABLE books(id,uuid,title,path,timestamp);
                CREATE TABLE data(book,format);
                CREATE TABLE tags(id,name);
                CREATE TABLE books_tags_link(book,tag);
                CREATE TABLE series(id,name);
                CREATE TABLE books_series_link(book,series);
                CREATE TABLE languages(id,lang_code);
                CREATE TABLE books_languages_link(book,lang_code,item_order);
                CREATE TABLE authors(id,name);
                CREATE TABLE books_authors_link(id,book,author);
                INSERT INTO books VALUES (1,'a','One','P',5),(2,'b','Two','Q',9),(3,'c','Three','R',7),
                                         (4,'d','Four','S',3);
                INSERT INTO data VALUES (1,'CBZ'),(1,'CBT'),(2,'CBR'),(3,'EPUB'),(4,'CBT');
                INSERT INTO tags VALUES (1,'原作：Ａ'),(2,'原作:a'),(3,'角色:A'),(4,'Blue'),(5,'Other');
                INSERT INTO books_tags_link VALUES (1,1);
                INSERT INTO series VALUES (1,'Series');
                INSERT INTO books_series_link VALUES (1,1);
                INSERT INTO languages VALUES (1,'jpn'),(2,'zho');
                INSERT INTO books_languages_link VALUES (1,2,1),(1,1,0);
                INSERT INTO authors VALUES (1,'One'),(2,'Two'),(3,'Three');
                INSERT INTO books_authors_link VALUES (1,2,3),(2,4,1);
            """)
        with closing(sqlite3.connect(self.files[1])) as db:
            db.executescript("""
                CREATE TABLE ai_tag(book_id,book_uuid,tag_id,tag_name,state);
                INSERT INTO ai_tag VALUES (1,'a',2,'原作:a','accepted'),(1,'a',3,'角色:A','promoted'),
                    (1,'a',4,'Blue','accepted'),(1,'a',5,'Other','pending'),(2,'old',3,'角色:A','accepted'),
                    (2,'b',4,'BLUE','accepted'),(2,'b',1,'原作：Ａ','rejected'),(4,'d',6,'Gone','accepted');
            """)
        directory = {
            'profiles': {key: dict(kind='作者' if key.startswith('a') else '社團', name=name)
                         for key, name in [('a1', 'One'), ('a2', 'Two'), ('a3', 'Three'), ('g1', 'Team')]},
            'original': {'1': 'a1', '2': 'a2', '3': 'a3'},
            'books': {'1': dict(uuid='a', credits=[['a1', 'One'], ['a2', 'Two'], ['g1', 'Team']]),
                      '2': dict(uuid='old', credits=[['a1', 'One']]), '4': dict(uuid='d', credits=[])},
        }
        with closing(sqlite3.connect(self.files[2])) as db, db:
            db.executescript('PRAGMA user_version=1; CREATE TABLE directory(key,value);')
            db.executemany('INSERT INTO directory VALUES (?,?)', [(k, json.dumps(v)) for k, v in directory.items()])
        with closing(sqlite3.connect(self.files[3])) as db:
            db.executescript("CREATE TABLE creator_merges(alias,canonical); "
                             "INSERT INTO creator_merges VALUES ('a1','a2'),('a3','g1');")

    def test_comics_read_only_and_validated_ai(self):
        before = [(p.stat().st_mtime_ns, p.read_bytes()) for p in self.files]
        books = load_books(*self.files)
        self.assertEqual(list(books), [2, 1, 4])
        self.assertGreater(books[2]['newest'], books[1]['newest'])
        self.assertEqual(books[1]['manual'], ('原作：Ａ',))
        self.assertEqual(books[1]['ai'], ('角色:A', 'Blue'))
        self.assertEqual(books[1]['series'], ('Series',))
        self.assertEqual(books[1]['language'], 'jpn')
        self.assertEqual(books[2]['ai'], ())
        self.assertEqual(books[4]['ai'], ())
        self.assertEqual(books, load_books(*self.files))
        self.assertEqual(before, [(p.stat().st_mtime_ns, p.read_bytes()) for p in self.files])

    def test_merged_author_stale_uuid_and_deliberately_empty_credit(self):
        books = load_books(*self.files)
        self.assertEqual(books[1]['authors'], ('a2',))
        self.assertEqual(books[1]['author'], 'Two')
        self.assertEqual(books[2]['authors'], ())
        self.assertEqual(books[4]['authors'], ())
        self.assertEqual(books[4]['author'], '')
        with closing(sqlite3.connect(self.files[3])) as db, db:
            db.execute("DELETE FROM creator_merges WHERE alias='a1'")
        self.assertEqual(load_books(*self.files)[1]['authors'], ('a1', 'a2'))


class DiscoveryScopeTest(TestCase):
    def test_accounts_rechecked_with_shared_metadata(self):
        import test_personal_home as fixture
        from sqlalchemy import text
        from cps import constants, ub

        base = fixture.HomeTest()
        self.addCleanup(base.doCleanups)
        base.setUp()
        app = base.client.application
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'picks.db'
        books = {k: dict(uuid=f'book-{k}', title='', authors=(), series=(), ai=(),
                         manual=('原作:五等分的新娘',)) for k in (1, 4, 5, 33)}
        first, second = base.session.query(ub.User).order_by(ub.User.id).all()
        first.denied_tags = '角色:Ａ'
        base.session.add(ub.AdvancedPreferences(user_id=1, revision='1', settings=dict(
            pins=['原作:Blue'], scope='name', fold=False, rules=[dict(text='blue', enabled=True)])))
        for i, reason in [(1, 'dismissed'), (2, 'hidden'), (3, 'reduced'), (33, 'hidden')]:
            base.session.add(ub.HomeSignal(user_id=1, book_id=i, **{reason: True}))
        base.session.commit()
        with base.engine.begin() as conn:
            conn.execute(text("INSERT INTO tags VALUES (1,'原作:Blue'),(2,'角色:BLUE')"))
        with patch.object(fixture.cps, 'calibre_db', fixture.home.calibre_db):
            with app.test_request_context('/', headers={'X-Account': '1'}):
                allowed, hidden, blocked = user_scope()
                self.assertEqual(allowed[1], 'book-1')
                self.assertNotIn(33, allowed)
                self.assertEqual(hidden, {'角色:a', '角色:blue'})
                self.assertEqual(blocked, {1, 2, 3})
                refresh(path, 1, {k: b for k, b in books.items() if k in allowed}, {},
                        hidden_tags=hidden, blocked=blocked)
                self.assertEqual(for_reader(path, 4)['same'], [(5, '同原作')])
                self.assertIsNone(for_reader(path, 4, include_ai=False))
            for uid in ('2', '99'):
                with app.test_request_context('/', headers={'X-Account': uid}):
                    self.assertEqual(user_scope(), ({}, set(), set()))
                    self.assertFalse(any(for_reader(path, 4).values()))
            second.role = constants.ROLE_VIEWER
            base.session.commit()
            base.denied = {1}
            with app.test_request_context('/', headers={'X-Account': '2'}):
                allowed, hidden, blocked = user_scope()
                self.assertNotIn(1, allowed)
                self.assertIn(33, allowed)
                self.assertEqual((hidden, blocked), (set(), set()))
                self.assertIsNone(for_reader(path, 4))
                refresh(path, 2, {k: b for k, b in books.items() if k in allowed}, {})
                self.assertEqual([k for k, _ in for_reader(path, 4)['same']], [5, 33])
                base.denied.add(5)
                self.assertEqual(for_reader(path, 4)['same'], [(33, '同原作')])
                self.assertFalse(any(for_reader(path, 5).values()))
