"""P6 receipts are private observations; they cannot create profiles or start discovery."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from cps.tasks.intake_creators import collect
from scripts.creator_discovery import _inventory


class CreatorIntakeTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.directory = self.root / 'directory.db'
        self.discovery = self.root / 'discovery.db'
        self.edits = self.root / 'edits.db'
        self.books = {i: {'uuid': str(i)} for i in range(1, 7)}
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.executescript("""
                CREATE TABLE authors(id,name);
                INSERT INTO authors VALUES (1,'A'),(2,'Unknown');
                CREATE TABLE books_authors_link(book,author);
                CREATE TABLE books(id,uuid,path);
                CREATE TABLE data(book,format,name);
            """)
            for book in self.books:
                db.execute("INSERT INTO books VALUES (?,?,'')", (book, str(book)))
                db.execute("INSERT INTO books_authors_link VALUES (?,?)", (book, 2 if book == 2 else 1))
        profiles = {key: dict(name=key, kind='作者', aliases=[], primary=[], urls=[], related=[], books=books)
                    for key, books in [('a1', [1, 4, 5]), ('a2', [3])]}
        data = dict(profiles=profiles, original={'1': 'a1', '2': 'a2'}, books={
            '1': dict(uuid='1', credits=[['a1', 'A']]),
            '2': dict(uuid='2', single_credit=True, credits=[]),
            '3': dict(uuid='3', credits=[['a2', 'B']]),
            '4': dict(uuid='old', credits=[['a1', 'A']]),
            '5': dict(uuid='5', single_credit=True, credits=[['a1', 'old']])})
        with closing(sqlite3.connect(self.directory)) as db, db:
            db.execute("PRAGMA user_version=1")
            db.execute("CREATE TABLE directory(key,value)")
            db.executemany("INSERT INTO directory VALUES (?,?)", ((k, json.dumps(v)) for k, v in data.items()))
        with closing(sqlite3.connect(self.discovery)) as db, db:
            db.execute("CREATE TABLE discovery_books(book,uuid,fingerprint,status)")
            inventory = _inventory(self.root)
            for i, status in enumerate(['baseline', 'done', 'queued', 'failed', 'done'], 1):
                db.execute("INSERT INTO discovery_books VALUES (?,?,?,?)",
                           (i, str(i), 'old' if i == 5 else inventory[i][1], status))

    def read(self):
        return collect(self.directory, self.discovery, self.books, library=self.root, edits=self.edits)

    def test_independent_states_and_merged_or_unsigned_credits(self):
        with closing(sqlite3.connect(self.edits)) as db, db:
            db.execute("CREATE TABLE creator_merges(alias,canonical,operation,created)")
            db.execute("INSERT INTO creator_merges VALUES ('a2','a1','merge',1)")
        stamps = {p: p.stat().st_mtime_ns for p in self.root.iterdir()}
        result = self.read()
        self.assertEqual([result[b]['creator'] for b in self.books],
                         ['ok', 'unsigned', 'ok', 'stale', 'stale', 'missing'])
        self.assertEqual([result[b]['discovery'] for b in self.books],
                         ['baseline', 'done', 'queued', 'failed', 'stale', 'pending'])
        self.assertEqual(stamps, {p: p.stat().st_mtime_ns for p in self.root.iterdir()})

    def test_reused_id_and_requested_scan_are_not_certified(self):
        self.books[1]['uuid'] = 'replacement'
        with closing(sqlite3.connect(self.discovery)) as db, db:
            db.execute("CREATE TABLE rescan_requests(book,uuid)")
            db.execute("INSERT INTO rescan_requests VALUES (2,'2')")
        result = self.read()
        self.assertEqual(result[1], dict(creator='stale', discovery='stale'))
        self.assertEqual(result[2]['discovery'], 'queued')

    def test_unavailable_or_old_sidecars_do_not_hide_independent_status(self):
        self.discovery.write_bytes(b"not a database")
        self.assertEqual(self.read()[1], dict(creator='ok', discovery='unavailable'))
        missing = self.root / 'missing.db'
        row = collect(missing, missing, self.books, library=self.root)[1]
        self.assertEqual(row, dict(creator='unavailable', discovery='unavailable'))
        self.assertFalse(missing.exists())
