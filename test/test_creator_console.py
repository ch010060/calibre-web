"""Admin submissions must use the reviewed revision, not client supplied artwork or names."""
import hashlib
import json
import sqlite3
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

import test_creator_directory as fixture
from cps import creator_console as console, creator_directory as directory, creator_review as review
from scripts import creator_maintenance as jobs


class ConsoleTests(TestCase):
    def setUp(self):
        fixture.CreatorTest.setUp(self)
        fixture.CreatorTest.add_candidates(self)
        self.state = directory.sidecar('discovery')
        with closing(sqlite3.connect(self.state)) as db, db:
            db.executescript("""
                CREATE TABLE discovery_books(book PRIMARY KEY,uuid);
                INSERT INTO discovery_books VALUES(1,'x');
                CREATE TABLE discovery_candidates(book,key,kind,value,evidence);
                INSERT INTO discovery_candidates VALUES
                  (1,'a1','merge','a2','{"page":2}'),
                  (1,'a1','alias','Andy','{"page":2}'),
                  (1,'a1','account','https://x.com/author','{"page":5}');
            """)
        self.url = '/creators/review?tab='

    def post(self, tab, action, **data):
        return self.client.post(self.url + tab, data=dict(action=action, **data))

    def test_protected_pages_and_suppression(self):
        with patch.object(console, '_runs', return_value=[]):
            for tab in ('overview', 'portraits', 'portraits&density=list', 'merge&q=a1',
                        'merge&canonical=a1&alias=a2', 'discovery', 'history', 'banners'):
                response = self.client.get(self.url + tab)
                self.assertEqual(response.status_code, 200, tab)
                self.assertNotIn(b'javascript:', response.data)
        self.assertEqual(self.post('merge', 'ignore', left='a2', right='a1').status_code, 303)
        self.assertEqual(self.post('merge', 'unignore', left='a1', right='a2').status_code, 303)
        self.visible.clear()
        self.assertNotIn(b'Andy', self.client.get(self.url + 'discovery').data)
        self.user.role_admin = lambda: False
        self.assertEqual(self.post('merge', 'merge').status_code, 403)
        self.assertEqual(self.client.get(self.url + 'overview').status_code, 403)

    def test_identity_mismatch_is_visible_separately_from_fetch_errors(self):
        history = [dict(time='2026-12-27', creator_discovery=dict(sources=dict(failed=3))),
                   dict(time='2026-12-28', creator_discovery=dict(sources=dict(checked=4, identity=2, failed=1)))]
        with patch('cps.tasks.maintenance_history.history', return_value=history):
            html = self.client.get(self.url + 'overview').get_data(as_text=True)
        self.assertIn('身分待核對 2', html)
        self.assertIn('失敗 1', html)
        self.assertIn('失敗 3', html)

    def test_preview_conflict_alias_gate_and_undo(self):
        from cps import creator_merges
        directory.save_edit('a2', '', dict(aliases='["Pen"]'))
        plan = creator_merges.preview(directory.catalog(), 'a1', ['a2'])
        params = dict(canonical='a1', alias='a2', version=plan['version'])
        self.assertEqual(self.post('merge', 'merge', **params).status_code, 409)
        self.assertEqual(self.post('merge', 'merge', confirmed='1', **params).status_code, 303)
        data = directory.catalog()
        self.assertEqual(directory.matches('Pen'), [('a1', 'A')])
        self.assertEqual(self.post('merge', 'merge', confirmed='1', **params).status_code, 409)
        op = creator_merges.active(data)[0]['operation']
        self.assertEqual(self.post('merge', 'unmerge', operation=op).status_code, 303)
        self.assertEqual(directory.matches('Pen'), [('a2', 'B')])
        self.assertEqual(self.post('merge', 'unmerge', operation=op).status_code, 409)

    def test_batch_is_all_or_nothing(self):
        profiles = directory.catalog()['profiles']
        a = review.revision('a1', profiles['a1'])
        b = review.revision('a2', profiles['a2'])
        self.assertEqual(self.post('portraits', 'batch', key=['a1','a2'], revision_a1=a,
                                   revision_a2=b).status_code, 409)
        self.assertFalse(directory.sidecar('edits').exists())
        with self.assertRaises(Exception) as caught:
            directory.save_edits([('a1', '', dict(face=b'test'), False), ('a2', 'old', {}, False)])
        self.assertEqual(caught.exception.code, 409)
        self.assertNotIn('revision', directory.catalog()['profiles']['a1'])
        self.assertEqual(self.post('portraits', 'batch', key='a1', revision_a1=a).status_code, 303)
        self.assertEqual(self.post('portraits', 'batch', key='a1', revision_a1=a).status_code, 409)

    def hints(self):
        with self.client.application.test_request_context():
            data = directory.catalog()
            hints, _ = console.proposals(self.state, data['profiles'], self.visible, data)
            return {v['kind']:v for v in hints.values()}

    def test_approve_only_db_values_undo_and_stale_form(self):
        hints = self.hints()
        self.assertEqual(self.post('discovery', 'apply', id=hints['alias']['id'], value='fake').status_code, 303)
        self.assertEqual(directory.matches('Andy'), [('a1', 'A')])
        self.assertEqual(self.post('discovery', 'apply', id=hints['account']['id']).status_code, 409)
        self.assertEqual(self.post('discovery', 'apply', id=self.hints()['account']['id']).status_code, 303)
        self.assertIn('https://x.com/author', directory.catalog()['profiles']['a1']['extra_links'])
        self.assertEqual(fixture.CreatorTest.decision(self, 'undo', tab='history').status_code, 303)
        self.assertNotIn('extra_links', directory.catalog()['profiles']['a1'])
        self.assertEqual(self.post('discovery', 'dismiss', id=self.hints()['account']['id']).status_code, 303)
        self.assertNotIn('account', self.hints())

    def test_staged_photo_not_served_to_hidden_author(self):
        with closing(sqlite3.connect(self.path)) as db:
            raw = db.execute('SELECT image FROM photos').fetchone()[0]
        digest = hashlib.sha256(raw).hexdigest()
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute('CREATE TABLE source_candidates(key,field,site,account,original,hash,quality)')
            db.execute("INSERT INTO source_candidates VALUES('a1','banner','Pixiv','1','',?,'missing')", (digest,))
            db.execute('CREATE TABLE source_photos(hash,mime,image)')
            db.execute("INSERT INTO source_photos VALUES(?,'image/webp',?)", (digest, raw))
        item = self.hints()['banner']
        self.assertEqual(self.client.get(item['photo_url']).data, raw)
        self.visible.clear()
        self.assertEqual(self.client.get(item['photo_url']).status_code, 404)
        self.assertEqual(self.post('discovery', 'apply', id=item['id']).status_code, 409)
        self.visible[1] = 'Book'
        self.assertEqual(self.post('discovery', 'apply', id=item['id']).status_code, 303)
        self.assertEqual(directory.catalog()['profiles']['a1']['banner'], 'manual')
        self.assertEqual(self.client.get(item['photo_url']).status_code, 404)

    def test_manual_requests_coalesce(self):
        for _ in range(2):
            for action in ('rediscover', 'regenerate'):
                self.assertEqual(fixture.CreatorTest.decision(self, action).status_code, 303)
        with closing(sqlite3.connect(self.state)) as db:
            self.assertEqual(db.execute('SELECT * FROM rescan_requests').fetchall(), [(1, 'x')])
        self.assertEqual(jobs.artwork_requests(self.state), ('a1',))
        self.assertEqual(jobs.pending_banners(self.state, ('a1',)), ('a1',))
        self.assertEqual(jobs.artwork_requests(self.state, banners_done=('a1',)), ('a1',))
        self.assertEqual(jobs.pending_banners(self.state, ('a1',)), ())
        self.assertEqual(jobs.artwork_requests(self.state, ('a1',)), ())
        jobs.enqueue(self.state, 'a1')
        self.assertEqual(jobs.pending_banners(self.state, jobs.artwork_requests(self.state)), ('a1',))
