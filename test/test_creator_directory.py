"""Exercise catalogue permissions and manual edits with synthetic data only."""
import json
import sqlite3
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask, render_template
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader
from PIL import Image

from cps import creator_directory as directory


class VisibilityTest(unittest.TestCase):
    def test_large_hidden_profile_cannot_use_an_unrelated_visible_book(self):
        data = {'books': {'1': {'uuid': 'visible'}, '2': {'uuid': 'hidden'}},
                'profiles': {'a1': {'books': list(range(2, 803)), 'image': 'face', 'banner': 'art'}}}
        with patch.object(directory, 'calibre_db') as library, patch.object(directory, 'catalog', return_value=data):
            library.session.query.return_value.filter.return_value = [(1, 'visible', 'Book')]
            self.assertEqual(directory.visible(data), {1: 'Book'})
            self.assertFalse(directory.visible(data, range(2, 803)))
            self.assertEqual(directory.visible(data, range(1, 803)), {1: 'Book'})
            from werkzeug.exceptions import NotFound
            for banner in (True, False):
                with self.assertRaises(NotFound):
                    directory.portrait('a1', banner)


class CreatorTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'creators.db'
        book = {'uuid': 'x', 'credits': [['a1', 'A'], ['a2', 'B']]}
        common = dict(kind='作者', primary=[], image='', books=[1], related=['g1'],
                      urls=[['javascript:unsafe', '候選'], ['https://example.org/', '參考']])
        profiles = {'a1': dict(common, name='A', aliases=['Alpha']),
                    'a2': dict(common, name='B', aliases=['Beta']),
                    'g1': dict(common, name='Group', aliases=['社團名'], kind='社團', related=['a1', 'a2'])}
        with closing(sqlite3.connect(self.path)) as cx, cx:
            cx.execute('PRAGMA user_version=1')
            cx.execute('CREATE TABLE directory(key TEXT PRIMARY KEY, value TEXT)')
            for key, row in dict(profiles=profiles, original={'1': 'a1'}, books={'1': book}).items():
                cx.execute('INSERT INTO directory VALUES (?,?)', (key, json.dumps(row)))
        self.user = SimpleNamespace(is_authenticated=True, is_anonymous=False, role_admin=lambda: True,
                                    check_visibility=lambda flag: True)
        self.visible = {1: 'Book'}
        for name, value in dict(location=lambda: self.path, current_user=self.user,
                                visible=lambda data, ids=None: self.visible, render_title_template=render_template).items():
            override = patch.object(directory, name, value)
            override.start()
            self.addCleanup(override.stop)
        app = Flask(__name__)
        app.testing = True
        app.secret_key = 'test'
        app.jinja_loader = ChoiceLoader([DictLoader({'layout.html': '{% block body %}{% endblock %}'}),
                                        FileSystemLoader(str(Path(directory.__file__).parent / 'templates'))])
        app.jinja_env.globals['csrf_token'] = lambda: 'test'
        app.add_url_rule('/creators', 'web.creator_directory', directory.response)
        app.add_url_rule('/creators/<key>/edit', 'web.edit_creator', directory.edit, methods=['POST'])
        app.add_url_rule('/creators/<key>/portrait', 'web.creator_portrait', directory.portrait)
        app.add_url_rule('/creators/<key>/banner', 'web.creator_banner', lambda key: directory.portrait(key, True))
        app.add_url_rule('/author', 'web.author_list', lambda: '')
        app.add_url_rule('/book/<book_id>', 'web.show_book', lambda book_id: '')
        app.add_url_rule('/cover/<book_id>', 'web.get_cover', lambda book_id: '')
        self.client = app.test_client()

    def test_directory(self):
        self.assertEqual(directory.matches('ＡＬＰＨＡ'), [('a1', 'A')])
        page = self.client.get('/creators?q=作者：ＡＬＰＨＡ').get_data(as_text=True)
        self.assertIn('who=a1', page)
        self.assertNotIn('who=a2', page)
        page = self.client.get('/creators?who=g1').get_data(as_text=True)
        self.assertIn('who=a1', page)
        self.assertIn('who=a2', page)
        self.assertNotIn('javascript:', page)
        self.assertIn('https://example.org/', page)
        self.assertIsNone(directory.gallery(SimpleNamespace(id=1, uuid='new')))
        self.user.role_admin = lambda: False
        self.assertNotIn('csrf_token', self.client.get('/creators?original=1').get_data(as_text=True))
        self.assertEqual(self.client.post('/creators/a1/edit').status_code, 403)
        self.visible.clear()
        self.assertFalse(directory.matches('Alpha'))
        self.assertEqual(self.client.get('/creators?who=a1').status_code, 404)
        self.user.is_authenticated = False
        self.assertEqual(self.client.get('/creators').status_code, 404)

    def test_edit(self):
        def save(**values):
            return self.client.post('/creators/a1/edit', data=dict({'revision': ''}, **values)).status_code

        self.assertEqual(save(face=(BytesIO(b'bad'), 'image.png')), 400)
        image = BytesIO()
        Image.new('RGB', (90, 60)).save(image, 'PNG')
        image.seek(0)
        self.assertEqual(save(aliases='A\nNew name\nＮｅｗName', face=(image, 'a.png'),
                              banner=(BytesIO(image.getvalue()), 'b.png')), 303)
        html = self.client.get('/creators?who=a1').get_data(as_text=True)
        self.assertIn('/creators/a1/portrait', html)
        self.assertIn('/creators/a1/banner', html)
        self.assertEqual(self.client.get('/creators/a1/banner').status_code, 200)
        row = directory.catalog()['profiles']['a1']
        self.assertEqual(row['aliases'], ['New name'])
        self.assertIn('newname', row['terms'])
        self.assertEqual(save(aliases='stale'), 409)
        pic = self.client.get('/creators/a1/portrait')
        self.assertEqual(Image.open(BytesIO(pic.data)).size, (384, 384))
        self.visible.clear()
        self.assertEqual(self.client.get('/creators/a1/portrait').status_code, 404)
        self.visible[1] = 'Book'
        self.assertEqual(save(revision=row['revision'], face_mode='reset', reset_aliases='1'), 303)
        self.assertEqual(directory.catalog()['profiles']['a1']['aliases'], ['Alpha'])
        self.assertEqual(self.client.get('/creators/a1/portrait').status_code, 404)
