"""Directory overlay, concurrent decisions, visibility and reversible credits."""
import json
import re
from types import SimpleNamespace
from unittest import TestCase

from werkzeug.exceptions import BadRequest, Conflict, Forbidden, NotFound

import test_creator_directory as fixture
from cps import creator_directory as directory, creator_merges as merges


class MergeTests(TestCase):
    def setUp(self):
        fixture.CreatorTest.setUp(self)
        data = directory.catalog()
        data['profiles']['a2'].update(primary=[['X', 'https://x.com/artist']], books=[1, 2], ids=[2, 22])
        data['profiles']['a3'] = dict(data['profiles']['a1'], name='C', aliases=[], ids=[3], terms={'c'})
        data['original'].update({'2': 'a2', '22': 'a2', '3': 'a3'})
        data['books']['2'] = dict(uuid='y', credits=[['a2', 'B']], single_credit=True)
        self.visible[2] = 'Second'
        self.base = data
        self.raw = self.path.read_bytes()

    def combine(self, alias='a2', owner='a1', confirmed=False):
        info = merges.preview(directory.catalog(), owner, [alias])
        return merges.merge(owner, [alias], info['version'], confirmed=confirmed)

    def test_bound_merge_and_undo_forms(self):
        url = '/creators/review?tab=merge'
        html = self.client.get(url + '&canonical=a1&alias=a2&alias=a3').get_data(as_text=True)
        token = re.search(r'name="version" value="([0-9a-f]+)"', html)[1]
        payload = dict(canonical='a1', alias=['a2', 'a3'], version=token, action='merge')
        self.user.role_admin = lambda: False
        self.assertEqual(self.client.post(url, data=payload).status_code, 403)
        self.user.role_admin = lambda: True
        self.assertEqual(self.client.post(url, data=payload).status_code, 303)
        self.assertEqual(self.client.post(url, data=payload).status_code, 409)
        html = self.client.get(url).get_data(as_text=True)
        operation = re.search(r'name="operation" value="([0-9a-f]+)"', html)[1]
        payload = dict(operation=operation, action='unmerge')
        self.assertEqual(self.client.post(url, data=payload).status_code, 303)
        self.assertEqual(self.client.post(url, data=payload).status_code, 409)
        self.assertEqual(directory.catalog(), self.base)

    def test_credit_union_alias_links_and_undo(self):
        op = self.combine()
        data = directory.catalog()
        self.assertEqual(data['profiles']['a1']['books'], [1, 2])
        self.assertEqual(data['profiles']['a1']['editable_books'], [1])
        self.assertEqual(data['profiles']['g1']['related'], ['a1'])
        self.assertEqual(data['books']['1']['credits'], [['a1', 'A']])
        self.assertEqual(data['original']['22'], 'a1')
        self.assertEqual(merges.active(data)[0]['names'], ['B'])
        book = SimpleNamespace(id=2, uuid='y', ordered_authors=[SimpleNamespace(name='B')])
        self.assertEqual(directory.gallery(book), [('a1', 'B', '')])
        self.assertEqual(directory.matches('Beta'), [('a1', 'A')])
        self.assertEqual(directory.matches('B'), [('a1', 'A')])
        for who in ('a2', 'a22'):
            self.assertTrue(self.client.get('/creators?who=' + who).location.endswith('/creators?who=a1'))
        self.assertIn('https://x.com/artist', self.client.get('/creators?who=a1').get_data(as_text=True))
        self.assertEqual(self.base['profiles']['g1']['related'], ['a1', 'a2'])
        self.assertEqual(self.base['original']['22'], 'a2')
        self.assertEqual(len(self.base['books']['1']['credits']), 2)
        merges.undo(op)
        self.assertFalse(merges.active(directory.catalog()))
        self.assertEqual(directory.catalog()['profiles'], self.base['profiles'])
        self.assertEqual(directory.gallery(book), [('a2', 'B', '')])
        self.assertEqual(directory.matches('B'), [('a2', 'B')])
        self.assertEqual(self.client.get('/creators?who=a2').status_code, 200)
        self.assertEqual(self.path.read_bytes(), self.raw)
        with self.assertRaises(Conflict):
            merges.undo(op)

    def test_manual_conflicts_and_concurrent_changes(self):
        draft = merges.preview(directory.catalog(), 'a1', ['a2'])
        rev = directory.save_edit('a1', '', dict(face=b'canonical', banner=b'native'))
        url = 'https://www.pixiv.net/users/21'
        second = directory.save_edit('a2', '', dict(face=b'alias', aliases=json.dumps(['Other']),
                                                     links=json.dumps([url])))
        with self.assertRaises(Conflict):
            merges.merge('a1', ['a2'], draft['version'], confirmed=True)
        self.assertEqual(merges.preview(directory.catalog(), 'a1', ['a2'])['conflicts'], ['a1', 'a2'])
        with self.assertRaises(Conflict):
            self.combine()
        op = self.combine(confirmed=True)
        self.assertEqual(self.client.get('/creators/a2/portrait').data, b'canonical')
        self.assertEqual(self.client.get('/creators/a2/banner').data, b'native')
        self.assertEqual(directory.matches('Other'), [('a1', 'A')])
        self.assertIn(url, self.client.get('/creators?who=a1').get_data(as_text=True))
        with self.assertRaises(Conflict):
            directory.save_edit('a2', second, dict(face=b'late'))
        directory.save_edit('a1', rev, dict(aliases=json.dumps(['New'])))
        merges.undo(op)
        self.assertEqual(self.client.get('/creators/a2/portrait').data, b'alias')
        self.assertEqual(directory.matches('Other'), [('a2', 'B')])
        self.assertEqual(directory.matches('New'), [('a1', 'A')])
        self.assertNotIn(url, self.client.get('/creators?who=a1').get_data(as_text=True))

    def test_group_merge_is_atomic_and_undo_token_cannot_revert_later_merge(self):
        plan = merges.preview(directory.catalog(), 'a1', ['a2', 'a3'])
        self.assertEqual(plan['books'], 2)
        with self.assertRaises(Conflict):
            merges.merge('a1', ['a2'], plan['version'])
        self.assertFalse(merges.active(directory.catalog()))
        del self.visible[2]
        with self.assertRaises(NotFound):
            merges.merge('a1', ['a2', 'a3'], plan['version'])
        self.visible[2] = 'Second'
        op = merges.merge('a1', ['a2', 'a3'], plan['version'])
        self.assertEqual(directory.catalog()['redirects'], {'a2': 'a1', 'a3': 'a1'})
        merges.undo(op)
        next_op = self.combine()
        with self.assertRaises(Conflict):
            merges.undo(op)
        self.assertEqual(merges.active(directory.catalog())[0]['operation'], next_op)

    def test_reject_hidden_circles_chains_and_stale_group_undo(self):
        for members in ([], ['a1'], ['g1'], ['a2', 'a2']):
            with self.assertRaises(BadRequest):
                merges.preview(directory.catalog(), 'a1', members)
        self.visible.clear()
        with self.assertRaises(NotFound):
            self.combine()
        self.visible.update({1: 'Book', 2: 'Second'})
        op = self.combine()
        with self.assertRaises(Conflict):
            self.combine('a1', 'a3')
        with self.assertRaises(Conflict):
            self.combine('a2', 'a3')
        other = self.combine('a3')
        self.user.role_admin = lambda: False
        with self.assertRaises(Forbidden):
            merges.undo(op)
        self.visible.clear()
        self.assertEqual(self.client.get('/creators?who=a2').status_code, 404)
        self.assertEqual(self.client.get('/creators/a2/portrait').status_code, 404)
        self.visible.update({1: 'Book', 2: 'Second'})
        self.user.role_admin = lambda: True
        merges.undo(op)
        self.assertEqual(directory.matches('C'), [('a1', 'A')])
        self.assertEqual(directory.matches('B'), [('a2', 'B')])
        merges.undo(other)
        self.assertEqual(directory.matches('C'), [('a3', 'C')])
