"""Hermetic D2 generation checks. No Swift, network, or real book files."""
import hashlib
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

from scripts import creator_backdrops as backdrop


def art(size, color):
    image = Image.new('RGB', size, color)
    image.paste('navy', (0, 0, size[0] // 2, size[1]))
    data = BytesIO()
    image.save(data, 'JPEG')
    return data.getvalue()


class CreatorBackdropTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = self.root / 'creators.v2.db'
        self.output = self.root / 'creators.backdrops.db'
        self.edits = self.root / 'creators.edits.db'
        self.vision = patch.object(backdrop, 'analyze', side_effect=lambda paths, cache: {
            digest: dict(faces=[], text=[], rects=[[.55, .49, .7, .8]]) for digest in paths})
        self.analyze = self.vision.start()
        self.addCleanup(self.vision.stop)
        self.cover = art((700, 940), 'yellow')
        (self.root / 'cover.jpg').write_bytes(self.cover)
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.executescript("""
                CREATE TABLE books(id INTEGER, uuid TEXT, path TEXT, has_cover INTEGER);
                INSERT INTO books VALUES(1,'uid','.',1);
                CREATE TABLE tags(id INTEGER, name TEXT);
                INSERT INTO tags VALUES(1,'其他:畫集');
                CREATE TABLE books_tags_link(book INTEGER, tag INTEGER);
                INSERT INTO books_tags_link VALUES(1,1);
                CREATE TABLE data(book INTEGER,format TEXT,name TEXT);
                INSERT INTO data VALUES(1,'CBZ','pages');
            """)
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("CREATE TABLE directory(key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE photos(hash TEXT PRIMARY KEY, image BLOB)")
            db.execute("INSERT INTO photos VALUES ('native',?)", (art((960, 440), 'teal'),))
            profiles = dict(a=dict(books=[1]), g=dict(books=[1], banner='native'),
                            skip=dict(books=[1], skip_banner=True))
            db.executemany("INSERT INTO directory VALUES (?,?)", [
                ('profiles', json.dumps(profiles)), ('books', json.dumps({'1': {'uuid': 'uid'}}))])

    def build(self):
        return backdrop.build_creator_backdrops(self.catalog, self.root, self.output)

    def rows(self):
        with backdrop.read_only(self.output) as db:
            db.row_factory = sqlite3.Row
            return {r['key']: r for r in db.execute('SELECT * FROM backdrops')}

    def pages(self, img):
        with zipfile.ZipFile(self.root / 'pages.cbz', 'w') as cbz:
            cbz.writestr('1.jpg', self.cover)
            cbz.writestr('2.jpg', self.cover)
            cbz.writestr('3.jpg', img)

    def test_equal_output_is_counted_only_for_automatic_rebuilds(self):
        self.build()
        with closing(sqlite3.connect(self.output)) as db, db:
            db.execute("UPDATE backdrops SET fingerprint='prior:prior' WHERE key='g'")
        self.assertEqual(self.build().get('repeated'), 1)
        manual = backdrop.build_creator_backdrops(self.catalog, self.root, self.output, regenerate=('g',))
        self.assertNotIn('repeated', manual)

    def test_native_cover_fronts_and_idempotence(self):
        self.pages(art((970, 650), 'orange'))
        self.assertEqual(self.build(), dict(written=2, unchanged=0, removed=0))
        rows = self.rows()
        self.assertEqual(set(rows), {'a', 'g'})
        self.assertEqual((rows['a']['mode'], json.loads(rows['a']['sources'])), ('spread', {'1': 'uid'}))
        self.assertEqual((rows['g']['mode'], rows['g']['native'], rows['g']['sources']), ('native', 'native', '{}'))
        for row in rows.values():
            for variant, size in zip(('desktop', 'tablet', 'mobile'), backdrop.SIZES):
                with Image.open(BytesIO(row[variant])) as im:
                    self.assertEqual((im.format, im.size), ('WEBP', size))
        stamp = self.output.stat().st_mtime_ns
        self.analyze.reset_mock()
        with patch.object(backdrop, 'read_art', side_effect=AssertionError):
            self.assertEqual(self.build(), dict(written=0, unchanged=2, removed=0))
        self.analyze.assert_not_called()
        self.assertEqual(stamp, self.output.stat().st_mtime_ns)
        (self.root / 'pages.cbz').touch()
        with patch.object(backdrop, 'render', side_effect=AssertionError):
            self.assertEqual(self.build()['written'], 0)
        self.pages(self.cover)
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(self.rows()['a']['mode'], 'cover')
        self.pages(art((660, 970), 'coral'))
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(self.rows()['a']['mode'], 'title')
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute("UPDATE tags SET name='R18'")
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(self.rows()['a']['mode'], 'cover')

    def test_manual_hidden_choice_and_source_removal(self):
        self.build()
        with closing(sqlite3.connect(self.edits)) as db, db:
            db.executescript("""
                CREATE TABLE edits(key TEXT, banner BLOB);
                INSERT INTO edits VALUES('a',x'01');
                CREATE TABLE banner_choices(key TEXT, mode TEXT, book_id INTEGER);
                INSERT INTO banner_choices VALUES('g','color',1);
            """)
        before = self.edits.read_bytes()
        self.assertEqual(self.build(), dict(written=1, unchanged=0, removed=1))
        self.assertEqual(self.edits.read_bytes(), before)
        row = self.rows()['g']
        self.assertEqual((row['requested_mode'], row['requested_book'], row['native']), ('color', 1, None))
        with closing(sqlite3.connect(self.edits)) as db, db:
            db.execute("UPDATE edits SET banner=x''")
            db.execute("UPDATE banner_choices SET mode='collage'")
        self.assertEqual(self.build()['removed'], 1)
        self.assertFalse(self.rows())

    def test_background_overrides_never_written_or_invalidated(self):
        self.build()
        with closing(sqlite3.connect(self.edits)) as db, db:
            db.executescript("""
                CREATE TABLE backgrounds(key TEXT PRIMARY KEY, image BLOB);
                INSERT INTO backgrounds VALUES('a',x'0199'), ('g',x'');
            """)
        before = self.edits.read_bytes()
        with patch.object(backdrop, 'render', side_effect=AssertionError):
            self.assertEqual(self.build(), dict(written=0, unchanged=2, removed=0))
        (self.root / 'cover.jpg').write_bytes(art((720, 970), 'brown'))
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(self.edits.read_bytes(), before)

    def test_corrupt_and_outside_archives_never_used(self):
        (self.root / 'pages.cbz').write_bytes(b'broken')
        self.assertEqual(self.build()['written'], 2)
        self.assertEqual(self.rows()['a']['mode'], 'cover')
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute("UPDATE data SET name='../outside'")
        with patch.object(backdrop, 'front_art', side_effect=AssertionError):
            self.assertEqual(self.build()['written'], 0)
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute("UPDATE books SET path='../outside'")
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(self.rows()['a']['mode'], 'color')

    def test_prior_banner_tiebreak_and_shared_art(self):
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute("INSERT INTO books VALUES(2,'second','.',1)")
        with closing(sqlite3.connect(self.catalog)) as db, db:
            for key, data in [('profiles', {'a': {'books': [1, 2]}, 'b': {'books': [2]}}),
                              ('books', {'1': {'uuid': 'uid'}, '2': {'uuid': 'second'}})]:
                db.execute('UPDATE directory SET value=? WHERE key=?', (json.dumps(data), key))
        banners = self.root / 'creators.banners.db'
        with closing(sqlite3.connect(banners)) as db, db:
            db.execute('CREATE TABLE banners(key TEXT PRIMARY KEY,sources TEXT)')
            db.execute("INSERT INTO banners VALUES('a',?)", (json.dumps({'2': 'second'}),))
        with patch.object(backdrop, 'render', wraps=backdrop.render) as render:
            self.assertEqual(self.build()['written'], 2)
            self.assertEqual(render.call_count, len(backdrop.SIZES))
        self.assertEqual(json.loads(self.rows()['a']['sources']), {'2': 'second'})
        previous = self.output.read_bytes()
        with closing(sqlite3.connect(banners)) as db, db:
            db.execute('UPDATE banners SET sources=?', (json.dumps({'1': 'uid', '2': 'second'}),))
        with patch.object(backdrop, 'render', side_effect=AssertionError):
            self.assertEqual(self.build(), dict(written=0, unchanged=2, removed=0))
        self.assertEqual(self.output.read_bytes(), previous)
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute("UPDATE books SET uuid='replacement' WHERE id=2")
        self.assertEqual(self.build()['written'], 1)
        self.assertEqual(json.loads(self.rows()['a']['sources']), {'1': 'uid'})

    def test_last_work_removes_shared_front_analysis_only_after_last_reference(self):
        front = art((960, 720), 'orange')
        self.pages(front)
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("UPDATE directory SET value=? WHERE key='profiles'",
                       (json.dumps({'a': {'books': [1]}, 'g': {'books': [1]}}),))
        self.build()
        digest = hashlib.sha256(front).hexdigest()
        with closing(sqlite3.connect(self.output)) as db, db:
            db.execute('CREATE TABLE vision_v2(sha256 TEXT PRIMARY KEY, boxes TEXT)')
            db.execute("INSERT INTO vision_v2 VALUES (?, '{}')", (digest,))
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("UPDATE directory SET value=? WHERE key='profiles'",
                       (json.dumps({'g': {'books': [1]}}),))
        with patch.object(backdrop, 'front_art', side_effect=AssertionError):
            self.assertEqual(self.build()['removed'], 1)
        with backdrop.read_only(self.output) as db:
            self.assertEqual(db.execute('SELECT sha256 FROM vision_v2').fetchall(), [(digest,)])
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute('DELETE FROM books')
        self.assertEqual(self.build()['removed'], 1)
        with backdrop.read_only(self.output) as db:
            self.assertFalse(db.execute('SELECT * FROM vision_v2').fetchall())
            self.assertFalse(db.execute('SELECT * FROM vision_sources').fetchall())

    def test_cache_reuse_and_changed_source(self):
        banners = self.root / 'creators.banners.db'
        with closing(sqlite3.connect(banners)) as db, db:
            db.execute('CREATE TABLE vision_v2(sha256 TEXT PRIMARY KEY,boxes TEXT)')
            db.execute('INSERT INTO vision_v2 VALUES(?,?)', (hashlib.sha256(self.cover).hexdigest(),
                                                             json.dumps(dict(rects=[], text=[], faces=[]))))
        before = banners.read_bytes()
        self.build()
        self.assertEqual(banners.read_bytes(), before)
        self.assertEqual(len(self.analyze.call_args.args[0]), 1)
        (self.root / 'cover.jpg').write_bytes(art((720, 970), 'brown'))
        old = self.output.read_bytes()
        self.analyze.side_effect = RuntimeError('unavailable')
        with self.assertRaises(RuntimeError):
            self.build()
        self.assertEqual(old, self.output.read_bytes())
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute("UPDATE books SET uuid='changed'")
        self.assertEqual(self.build()['removed'], 2)
        for path in (self.catalog, banners, self.edits, self.root / 'metadata.db'):
            with self.assertRaises(ValueError):
                backdrop.build_creator_backdrops(self.catalog, self.root, path)
