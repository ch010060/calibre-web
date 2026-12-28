"""Offline discovery must not require a running web app, model or search server."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts.discovery_cache import lookup, refresh, scope_key
from scripts.discovery_rank import Catalog


def book(key, *tags, title="", series=(), ai=(), author=None):
    return dict(uuid=str(key), title=title, authors=(author or str(key),), manual=tags,
                ai=ai, series=series, newest=key)


class DiscoveryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'cluster.db'
        self.books = {
            1: book(1, "五等分の花嫁", "其他:畫集"),
            2: book(2, "原作:五等分的新娘"),
            3: book(3, "原作:よるのないくに", title="新月の花嫁"),
            4: book(4, "五等分の花嫁", author="1"),
            5: book(5, "五等分の花嫁", title="Fate/Grand Order"),
            6: book(6, "其他:單行本", "主題:山", "場景:森林"),
            7: book(7, "其他:單行本", "主題:山", ai=("場景:森林",)),
        }
        self.allowed = {i: b['uuid'] for i, b in self.books.items()}
        self.vectors = {i: np.array([1, i / 10], dtype=np.float32) for i in self.books}
        self.scope = scope_key('user1')

    def build(self, **kwargs):
        return refresh(self.path, 'user1', self.books, self.vectors, **kwargs)

    def test_pause_does_not_publish_partial_results(self):
        self.build()
        before = self.path.read_bytes()
        self.books.update({i: book(i, '五等分の花嫁') for i in range(8, 81)})
        calls = iter(range(4))

        def pause():
            if next(calls) == 3:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            self.build(guard=pause)
        self.assertEqual(before, self.path.read_bytes())
        self.assertGreater(self.build()['written'], 0)

    def test_origin_and_access(self):
        self.build()
        self.assertEqual([k for k, _ in lookup(self.path, self.scope, 1, self.allowed)['same']], [2])
        self.assertFalse(lookup(self.path, self.scope, 5, self.allowed)['same'])
        for bad in (1, 2):
            self.assertFalse(lookup(self.path, self.scope, 1, {**self.allowed, bad: 'new'})['same'])
        self.assertFalse(lookup(self.path, scope_key('user2'), 1, self.allowed)['same'])
        self.assertFalse(lookup(self.path, self.scope, 1, self.allowed, blocked={2})['same'])
        self.assertFalse(lookup(self.path, self.scope, 1, self.allowed, blocked=iter([2]))['same'])
        self.assertEqual(self.build(blocked=iter([2, 1]))['removed'], 2)

    def test_idempotence_and_tag_update(self):
        self.assertEqual(self.build()['ranked'], len(self.books))
        before = self.path.stat().st_mtime_ns
        self.assertEqual(self.build()['ranked'], 0)
        self.assertEqual(self.path.stat().st_mtime_ns, before)
        self.books[2] = book(2, '原作:よるのないくに')
        stats = self.build()
        self.assertEqual(stats['neighbors'], 0)
        self.assertFalse(lookup(self.path, self.scope, 1, self.allowed)['same'])
        self.assertEqual(self.build()['written'], 0)

    def test_distinct_preferences(self):
        self.build()
        self.build(hidden_tags={'五等分の花嫁'})
        self.assertFalse(lookup(self.path, scope_key('user1', hidden_tags={'五等分の花嫁'}),
                                1, self.allowed)['same'])
        self.assertTrue(lookup(self.path, self.scope, 1, self.allowed)['same'])

    def test_empty_and_missing_vectors(self):
        self.assertFalse(lookup(self.path, self.scope, 1, self.allowed)['same'])
        self.vectors.clear()
        self.build()
        self.assertTrue(lookup(self.path, self.scope, 6, self.allowed)['similar'])
        self.build(include_ai=False)
        self.assertFalse(lookup(self.path, scope_key('user1', include_ai=False), 6, self.allowed)['similar'])
        self.books.clear()
        self.assertEqual(self.build()['removed'], 7)
        self.assertFalse(lookup(self.path, self.scope, 1, self.allowed)['same'])

    def test_incremental_matches_clean_rebuild(self):
        for i in range(8, 31):
            self.books[i] = book(i, '場景:森林', f'主題:{i % 6}')
            self.vectors[i] = np.array([i % 3, i], dtype=np.float32)
        self.build()
        del self.books[7]
        self.vectors.pop(13)
        self.vectors[22] = self.vectors[1]
        self.books[8] = book(8, '五等分の花嫁', author='2')
        self.books[31] = book(31, '其他:畫集', series=('畫集',))
        self.vectors[31] = self.vectors[3]
        stats = self.build(blocked={9})
        self.assertEqual(stats['removed'], 2)
        self.assertLess(stats['neighbors'], len(self.books))
        fresh = self.path.with_name('fresh.db')
        refresh(fresh, 'user1', self.books, self.vectors, blocked={9})

        def rows(path):
            with closing(sqlite3.connect(path)) as db:
                return [(i, json.loads(d), json.loads(s)) for i, d, s in db.execute(
                    'SELECT book,data,state FROM picks ORDER BY book')]

        self.assertEqual(rows(self.path), rows(fresh))
        self.assertEqual(self.build(blocked={9})['written'], 0)

    def test_failed_refresh_keeps_published_scope(self):
        self.build()
        del self.books[2]
        self.books[1] = book(1, '其他:畫集')
        with patch.object(Catalog, 'rank', side_effect=RuntimeError('interrupted')):
            with self.assertRaises(RuntimeError):
                self.build()
        for invalid in ([1, 2, 3], [0, 0], [float('nan'), 1]):
            self.vectors[1] = invalid
            with self.assertRaises(ValueError):
                self.build()
        self.assertEqual(lookup(self.path, self.scope, 1, self.allowed)['same'], [(2, '同原作')])

    def test_title_and_series_are_not_original_work_proof(self):
        self.books[8] = book(8, title='五等分の花嫁', series=('畫集',))
        self.books[9] = book(9, '原作:五等分的新娘', series=('Fate/Zero',))
        self.books[10] = book(10, ai=('原作:五等分的新娘',))
        cat = Catalog(self.books, self.vectors)
        cat.prepare()
        self.assertEqual(cat.conflicts, {5, 9})
        self.assertEqual(cat.rank(1)['same'], [(2, '同原作')])
        self.assertFalse(cat.rank(8)['same'])
        self.assertFalse(cat.rank(10)['same'])

    def test_small_library_does_not_force_unrelated_neighbors(self):
        cat = Catalog({i: book(i) for i in (1, 2, 3)}, {1: [1, 0], 2: [-1, 0], 3: [0, 1]})
        cat.prepare()
        self.assertFalse(any(cat.rank(1).values()))

    def test_reference_materials_are_distinct_from_generic_art_and_doujin(self):
        records = {1: book(1, '分類：設定資料集', '其他:畫集', '原作:藍'),
                   2: book(2, '其他:畫集', title='Official Design Works'),
                   3: book(3, '分類:同人誌'), 4: book(4, '原作:藍', '分類:同人誌'),
                   5: book(5, '分類:設定資料集', '原作:紅')}
        cat = Catalog(records, self.vectors)
        cat.prepare()
        self.assertEqual(cat.kind[1], '設定集')
        self.assertEqual(cat.rank(1), {'same': [(4, '同原作')], 'similar': [(2, '設定資料相近')]})

    def test_title_evidence_is_exploratory_even_without_vectors(self):
        cat = Catalog({1: book(1, title='五等分の花嫁 畫集'), 2: book(2, '原作:五等分的新娘')}, {})
        cat.prepare()
        self.assertEqual(cat.rank(1), {'same': [], 'similar': [(2, '作品名稱相近')]})

    def test_one_way_neighbors_need_independent_unambiguous_evidence(self):
        # Eight neighbors leave six other books even after excluding a coauthor.
        records = {i: book(i) for i in range(1, 10)}
        vectors = {1: [1, 1], **{i: [1, 0] for i in range(2, 10)}}

        def suggestions():
            cat = Catalog(records, vectors)
            cat.prepare()
            self.assertFalse(cat.mutual[1])
            rows = cat.rank(1)
            self.assertFalse(rows['same'])
            return [i for i, _ in rows['similar']]

        records[2] = book(2, '原作:藍')
        records[2]['authors'] = ('first', 'second')
        records[3] = book(3, '原作:藍', author='second')
        self.assertFalse(suggestions())
        records[3] = book(3, '原作:藍')
        self.assertEqual(suggestions(), [2, 3])
        records[4] = book(4, '原作:紅')
        records[5] = book(5, '原作:紅')
        self.assertFalse(suggestions())
        records[1] = book(1, '角色:雲')
        records[6] = book(6, '角色:雲')
        self.assertEqual(suggestions(), [6])
