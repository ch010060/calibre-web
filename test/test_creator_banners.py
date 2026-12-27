"""Offline banner checks with a synthetic Calibre library."""
import json
import sqlite3
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from scripts.creator_banners import build_creator_banners


class CreatorBannersTest(unittest.TestCase):
    def setUp(self):
        vision = patch('scripts.creator_banners.analyze',
                       side_effect=lambda paths, cache: {
                           d: dict(rects=[], text=[], faces=[]) for d in paths})
        self.vision = vision.start()
        self.addCleanup(vision.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = self.root / 'creators.db'
        self.edits = self.root / 'creators.edits.db'
        self.output = self.root / 'creators.banners.db'
        self.profiles = dict(a1=dict(books=[1]), a2=dict(books=[1, 2]),
                             g1=dict(books=[1, 2, 3], banner='logo', badge=[200, 40]),
                             a3=dict(books=[1], banner='native'),
                             a4=dict(books=[1], skip_banner=True))
        books = {}
        with closing(sqlite3.connect(self.root / 'metadata.db')) as cx, cx:
            cx.execute('CREATE TABLE books(id INTEGER, uuid TEXT, path TEXT, has_cover INTEGER)')
            for b, color in enumerate(('red', 'green', 'blue'), 1):
                (self.root / str(b)).mkdir()
                Image.new('RGB', (160, 240), color).save(self.root / str(b) / 'cover.jpg')
                books[str(b)] = {'uuid': 'uuid' + str(b)}
                cx.execute('INSERT INTO books VALUES (?,?,?,1)', (b, books[str(b)]['uuid'], str(b)))
        with closing(sqlite3.connect(self.catalog)) as cx, cx:
            cx.execute('CREATE TABLE directory(key TEXT PRIMARY KEY, value TEXT)')
            cx.executemany('INSERT INTO directory VALUES (?,?)', [('profiles', json.dumps(self.profiles)),
                                                                 ('books', json.dumps(books))])

    def build(self):
        return build_creator_banners(self.catalog, self.root, self.output)

    def rows(self):
        with closing(sqlite3.connect(self.output)) as cx:
            cx.row_factory = sqlite3.Row
            return {row['key']: row for row in cx.execute('SELECT * FROM banners')}

    def test_equal_output_is_counted_only_for_automatic_rebuilds(self):
        self.build()
        with closing(sqlite3.connect(self.output)) as db, db:
            db.execute("UPDATE banners SET fingerprint='prior:prior' WHERE key='a1'")
        self.assertEqual(self.build().get('repeated'), 1)
        manual = build_creator_banners(self.catalog, self.root, self.output, regenerate=('a1',))
        self.assertNotIn('repeated', manual)

    def test_incremental(self):
        self.assertEqual(self.build(), dict(written=3, unchanged=0, removed=0))
        self.assertEqual(self.output.stat().st_mode & 0o077, 0)
        rows = self.rows()
        self.assertEqual({k: row['mode'] for k, row in rows.items()},
                         {'a1': 'single', 'a2': 'hybrid', 'g1': 'hybrid'})
        self.assertEqual(json.loads(rows['g1']['sources']), {'1': 'uuid1', '2': 'uuid2', '3': 'uuid3'})
        for row in rows.values():
            for column, size in [('desktop', (1800, 504)), ('mobile', (900, 536))]:
                with Image.open(BytesIO(row[column])) as result:
                    result.load()
                    self.assertEqual((result.format, result.size), ('WEBP', size))
        modified = self.output.stat().st_mtime_ns
        self.profiles['g1']['name'] = 'Changed'
        with closing(sqlite3.connect(self.catalog)) as cx, cx:
            cx.execute("UPDATE directory SET value=? WHERE key='profiles'", (json.dumps(self.profiles),))
        self.vision.reset_mock()
        with patch('PIL.Image.open', side_effect=AssertionError):
            self.assertEqual(self.build(), dict(written=0, unchanged=3, removed=0))
        self.vision.assert_not_called()
        self.assertEqual(self.output.stat().st_mtime_ns, modified)

        Image.new('RGB', (160, 240), 'yellow').save(self.root / '3' / 'cover.jpg')
        self.assertEqual(self.build(), dict(written=1, unchanged=2, removed=0))
        self.assertNotEqual(self.rows()['g1']['desktop'], rows['g1']['desktop'])

    def test_editor_choices_and_manual_priority(self):
        self.build()
        with closing(sqlite3.connect(self.edits)) as cx, cx:
            cx.execute('CREATE TABLE edits(key TEXT, banner BLOB)')
            cx.executemany('INSERT INTO edits VALUES (?,?)', [('a1', b'manual'), ('a2', b'')])
            cx.execute('CREATE TABLE banner_choices(key TEXT, mode TEXT, book_id INTEGER)')
            cx.executemany('INSERT INTO banner_choices VALUES (?,?,?)',
                           [('a1', 'native', None), ('a2', 'none', None),
                            ('g1', 'collage', 3), ('a3', 'color', 2)])
        self.assertEqual(self.build(), dict(written=2, unchanged=0, removed=2))
        rows = self.rows()
        self.assertEqual(list(json.loads(rows['g1']['sources'])), ['3', '1', '2'])
        self.assertEqual(rows['a3']['mode'], 'color')
        self.assertEqual(json.loads(rows['a3']['sources']), {'1': 'uuid1'})
        self.assertEqual(rows['g1']['mode'], 'collage')
        before = self.edits.read_bytes()
        self.assertEqual(self.build()['written'], 0)
        self.assertEqual(before, self.edits.read_bytes())
        with closing(sqlite3.connect(self.edits)) as cx, cx:
            cx.execute("UPDATE banner_choices SET mode='single' WHERE key='g1'")
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(json.loads(self.rows()['g1']['sources']), {'3': 'uuid3'})

    def test_versioned_catalog_uses_shared_manual_choices(self):
        versioned = self.root / 'creators.v2.db'
        versioned.write_bytes(self.catalog.read_bytes())
        with closing(sqlite3.connect(self.edits)) as cx, cx:
            cx.execute('CREATE TABLE edits(key TEXT, banner BLOB)')
            cx.execute("INSERT INTO edits VALUES ('a1', ?)", (b'manual',))
            cx.execute('CREATE TABLE banner_choices(key TEXT, mode TEXT, book_id INTEGER)')
            cx.execute("INSERT INTO banner_choices VALUES ('g1', 'single', 3)")
        build_creator_banners(versioned, self.root, self.output)
        self.assertNotIn('a1', self.rows())
        self.assertEqual(self.rows()['g1']['requested_book'], 3)

    def test_bad_first_cover_does_not_consume_a_slot(self):
        with closing(sqlite3.connect(self.edits)) as cx, cx:
            cx.execute('CREATE TABLE banner_choices(key TEXT, mode TEXT, book_id INTEGER)')
            cx.execute("INSERT INTO banner_choices VALUES ('a2', 'single', 1)")
        self.profiles['g1']['books'].append(4)
        (self.root / '4').mkdir()
        Image.new('RGB', (120, 240), 'yellow').save(self.root / '4' / 'cover.jpg')
        with closing(sqlite3.connect(self.root / 'metadata.db')) as cx, cx:
            cx.execute("INSERT INTO books VALUES (4, 'uuid4', '4', 1)")
        with closing(sqlite3.connect(self.catalog)) as cx, cx:
            books = json.loads(cx.execute("SELECT value FROM directory WHERE key='books'").fetchone()[0])
            books['4'] = {'uuid': 'uuid4'}
            cx.execute("UPDATE directory SET value=? WHERE key='books'", (json.dumps(books),))
            cx.execute("UPDATE directory SET value=? WHERE key='profiles'", (json.dumps(self.profiles),))
        first = self.root / '1' / 'cover.jpg'
        first.write_bytes(b'broken')
        self.build()
        self.assertEqual(list(json.loads(self.rows()['a2']['sources'])), ['2'])
        self.assertEqual(list(json.loads(self.rows()['g1']['sources'])), ['2', '3', '4'])
        with patch('PIL.Image.open', side_effect=AssertionError):
            self.assertEqual(self.build()['unchanged'], 3)
        Image.new('RGB', (120, 240), 'red').save(first)
        self.assertEqual(self.build()['written'], 3)
        self.assertEqual(list(json.loads(self.rows()['a2']['sources'])), ['1'])
        self.assertEqual(list(json.loads(self.rows()['g1']['sources'])), ['1', '2', '3'])
        extra = self.root / '4' / 'cover.jpg'
        image = Image.new('RGB', (120, 240), 'white')
        image.save(extra)
        with patch('scripts.creator_banners.compose', side_effect=AssertionError):
            self.assertEqual(self.build()['written'], 0)
        image.paste('navy', (20, 0, 100, 240))
        image.save(extra)
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(next(iter(json.loads(self.rows()['g1']['sources']))), '4')
        with closing(sqlite3.connect(self.edits)) as cx, cx:
            cx.execute("INSERT INTO banner_choices VALUES ('g1','auto',2)")
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(next(iter(json.loads(self.rows()['g1']['sources']))), '2')

    def test_vision_failure_keeps_previous_art(self):
        self.build()
        before = self.output.read_bytes()
        Image.new('RGB', (160, 240), 'yellow').save(self.root / '3' / 'cover.jpg')
        self.vision.side_effect = RuntimeError('unavailable')
        with self.assertRaises(RuntimeError):
            self.build()
        self.assertEqual(before, self.output.read_bytes())

    def test_invalid_sources(self):
        self.build()
        with closing(sqlite3.connect(self.root / 'metadata.db')) as cx, cx:
            cx.execute("UPDATE books SET uuid='replacement' WHERE id=1")
            cx.execute("UPDATE books SET path='../outside' WHERE id=2")
        (self.root / '3' / 'cover.jpg').write_bytes(b'broken')
        self.assertEqual(self.build(), dict(written=2, unchanged=0, removed=1))
        rows = self.rows()
        self.assertNotIn('a1', rows)
        for row in rows.values():
            self.assertEqual((row['mode'], row['sources']), ('color', '{}'))
        self.assertEqual(self.build(), dict(written=0, unchanged=2, removed=0))
        with self.assertRaises(ValueError):
            build_creator_banners(self.catalog, self.root, self.catalog)

    def test_only_unused_vision_entries_are_retired(self):
        import hashlib
        self.build()
        hashes = [hashlib.sha256((self.root / str(i) / 'cover.jpg').read_bytes()).hexdigest()
                  for i in (1, 2, 3)]
        with closing(sqlite3.connect(self.output)) as cx, cx:
            cx.execute('CREATE TABLE vision_v2(sha256 TEXT PRIMARY KEY, boxes TEXT)')
            cx.executemany("INSERT INTO vision_v2 VALUES (?, '{}')", [(h,) for h in hashes])
        with closing(sqlite3.connect(self.root / 'metadata.db')) as cx, cx:
            cx.execute('DELETE FROM books WHERE id=1')
        self.assertEqual(self.build()['removed'], 1)
        with closing(sqlite3.connect(self.output)) as cx:
            self.assertEqual({h for h, in cx.execute('SELECT sha256 FROM vision_v2')}, set(hashes[1:]))
