"""Exercise the opted-in gallery with synthetic account, library and ranking snapshots."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import text

import test_personal_home as fixture
from cps import collections_view, gallery_context, ub
from scripts.discovery_cache import refresh


class DiscoveryEndpointTest(TestCase):
    def setUp(self):
        home = fixture.HomeTest()
        self.addCleanup(home.doCleanups)
        home.setUp()
        self.home = home
        self.app = home.client.application
        self.app.add_url_rule('/discovery/<int:book_id>', 'web.discovery', fixture.web.discovery)
        self.app.add_url_rule('/similar/<int:book_id>', 'web.similar_books', fixture.web.similar_books)
        self.path = home.root / 'test-discovery.db'
        self.app.config['GALLERY_DISCOVERY_DB'] = self.path
        with home.engine.begin() as db:
            db.execute(text("INSERT INTO books_authors_link VALUES (4,3)"))
            db.execute(text("INSERT INTO tags VALUES (1,'其他:畫集')"))
            db.execute(text("INSERT INTO books_tags_link VALUES (5,1)"))
        self.book = SimpleNamespace(id=3, title='Source', uuid='book-3', authors=[SimpleNamespace(id=3, name='Author 3')],
                                    tags=[], data=[SimpleNamespace(format='CBZ')])
        for p in (patch.object(fixture.web, 'calibre_db', SimpleNamespace(get_filtered_book=lambda k: self.book)),
                  patch.object(fixture.web, 'check_read_formats', return_value=['cbz']),
                  patch.object(gallery_context, 'config', SimpleNamespace()),
                  patch.object(collections_view, '_page_counts', lambda keys: {key: 66 for key in keys})):
            p.start()
            self.addCleanup(p.stop)
        self.books = {k: dict(uuid=f'book-{k}', title='', authors=(str(k),), series=(), ai=(),
                              manual=('原作:五等分的新娘',)) for k in range(3, 34)}
        refresh(self.path, 1, self.books, {})

    def get(self, account=1, **kwargs):
        return self.home.client.get('/discovery/3', query_string=dict(account=account, **kwargs))

    def test_access_and_parameter_bounds(self):
        self.assertEqual(self.get(account=2).status_code, 403)
        self.assertEqual(self.home.client.get('/discovery/3?account=2', headers={'X-Account': '2'}).status_code, 403)
        for args in (dict(limit=25), dict(limit=0), dict(ai=2), dict(offset=-1), dict(limit='bad')):
            self.assertEqual(self.get(**args).status_code, 400)
        self.app.config['GALLERY_DISCOVERY_DB'] = None
        self.assertEqual(self.get().status_code, 404)

    def test_results_filter_all_visible_books_before_paging(self):
        def get(**args):
            with patch.object(fixture.web, 'render_title_template', side_effect=lambda *a, **kw: kw["results"]):
                return self.home.client.get("/similar/3", query_string={"account": "1", **args})
        for args in (dict(sort="unknown"), dict(lane="invalid"), dict(page=0), dict(page="x"),
                     dict(q="a" * 121), dict(dense=2), dict(ai="false")):
            self.assertEqual(get(**args).status_code, 400)
        self.assertEqual(get(account=2).status_code, 403)
        self.home.denied.add(7)
        response = get(page=2)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        second = response.get_json()
        self.assertEqual(second["counts"], {"same": 27, "similar": 0, "authors": 1})
        self.assertEqual([row["id"] for row in second["books"]], [30, 31, 32])
        self.assertEqual(get(q="TEST WRITER 32", page=99).get_json()["books"][0]["id"], 32)
        self.assertEqual(get(q="test writer 7").get_json()["total"], 0)
        self.assertEqual(get(kind="畫集").get_json()["total"], 1)
        self.assertEqual(get(lane="authors").get_json()["books"][0]["id"], 4)
        self.assertEqual(get(sort="title").get_json()["books"][0]["id"], 10)
        with patch.object(collections_view, "_page_counts", side_effect=lambda keys: {k: k for k in keys}):
            self.assertEqual(get(sort="pages").get_json()["books"][0]["id"], 32)

    def test_coauthors_share_one_lane_without_duplicate_books(self):
        self.book.authors.append(SimpleNamespace(id=5, name="Writer 5"))
        with self.home.engine.begin() as db:
            db.execute(text("INSERT INTO books_authors_link VALUES (3,5),(4,5)"))
        group, = self.get().get_json()["authors"]
        self.assertEqual(sorted(b["id"] for b in group["books"]), [4, 5])

    def test_same_author_priority_matches_gallery(self):
        from datetime import datetime
        with self.home.engine.begin() as db:
            db.execute(text("INSERT INTO books_authors_link VALUES (5,3),(6,3)"))
        self.home.session.add(ub.PersonalShelf(user_id=1, book_id=5, later_at=datetime.now()))
        self.home.session.commit()
        expected = self.get().get_json()["authors"][0]["books"]
        self.assertEqual(expected[0]["id"], 5)
        with patch.object(fixture.web, 'render_title_template', side_effect=lambda *a, **kw: kw["results"]):
            rows = self.home.client.get("/similar/3?account=1&lane=authors").get_json()["books"]
        self.assertEqual([row["id"] for row in rows], [row["id"] for row in expected])

    def test_live_permissions_before_offset_and_same_author_exclusion(self):
        self.home.denied.update({7, 15, 20})
        self.home.session.add(ub.HomeSignal(user_id=1, book_id=12, hidden=True))
        self.home.session.commit()
        before = self.path.stat().st_mtime_ns
        with patch.object(gallery_context, '_similar', side_effect=AssertionError):
            response = self.get()
            self.assertEqual(response.headers['Cache-Control'], 'private, no-store')
            first = response.get_json()
            self.assertEqual(first['authors'][0]['books'][0]['id'], 4)
            self.assertEqual(first['same'][0]['kind'], '畫集')
            self.assertEqual(first['more'], {'same': True, 'similar': False})
            second = self.get(offset=6, limit=24).get_json()
            self.assertFalse(second['more']['same'])
            self.assertFalse(second['authors'])
            ids = [b['id'] for b in first['same'] + second['same']]
            self.assertEqual(ids, [i for i in range(5, 33) if i not in {7, 12, 15, 20}])
            self.home.denied.add(5)
            self.assertEqual(self.get().get_json()['same'][0]['id'], 6)
            self.book.uuid = 'replaced'
            self.assertFalse(self.get().get_json()['same'])
        self.assertEqual(before, self.path.stat().st_mtime_ns)

    def test_removal_and_empty_page_differ_from_missing_snapshot(self):
        with patch.object(gallery_context, '_similar', return_value={}) as legacy:
            self.get(ai=0)
            legacy.assert_called_once()
            legacy.reset_mock()
            refresh(self.path, 1, {3: self.books[3]}, {})
            self.assertFalse(self.get().get_json()['same'])
            legacy.assert_not_called()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM pick_pages').fetchone()[0], 0)
