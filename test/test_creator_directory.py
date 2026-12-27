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


class BylineTest(unittest.TestCase):
    def test_explicit_single_byline_requires_matching_book_and_current_credit(self):
        row = dict(uuid='same', credits=[['a1', 'A']])
        data = dict(books={'1': row}, profiles={'a1': {'image': 'image'}})
        book = SimpleNamespace(id=1, uuid='same', ordered_authors=[SimpleNamespace(name='A')],
                               publishers=[SimpleNamespace(name='Press')])
        with patch.object(directory, 'catalog', return_value=data):
            self.assertEqual(directory.book_credit_mode(book), '')
            row['single_credit'] = True
            self.assertEqual(directory.book_credit_mode(book), 'author')
            self.assertEqual(directory.gallery(book), [('a1', 'A', 'image')])
            book.ordered_authors[0].name = 'Unknown'
            self.assertIsNone(directory.gallery(book))
            self.assertEqual(directory.book_credit_mode(book), 'publisher')
            book.publishers = []
            self.assertEqual(directory.book_credit_mode(book), 'blank')
            book.uuid = 'replacement'
            self.assertEqual(directory.book_credit_mode(book), '')
            self.assertIsNone(directory.gallery(book))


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
                                work_metadata=lambda ids, preview: {},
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
        app.jinja_env.globals['creator_monogram'] = directory.monogram
        app.add_url_rule('/creators', 'web.creator_directory', directory.response)
        from cps import creator_review
        app.add_url_rule('/creators/review', 'web.creator_review', creator_review.queue)
        app.add_url_rule('/creators/review', 'web.review_creator', creator_review.submit, methods=['POST'])
        app.add_url_rule('/creators/review/<key>/<field>', 'web.creator_candidate', creator_review.candidate)
        app.add_url_rule('/creators/<key>/edit', 'web.edit_creator', directory.edit, methods=['POST'])
        app.add_url_rule('/creators/<key>/portrait', 'web.creator_portrait', directory.portrait)
        app.add_url_rule('/creators/<key>/banner', 'web.creator_banner', lambda key: directory.portrait(key, True))
        app.add_url_rule('/author', 'web.author_list', lambda: '')
        app.add_url_rule('/book/<book_id>', 'web.show_book', lambda book_id: '')
        app.add_url_rule('/cover/<book_id>', 'web.get_cover', lambda book_id: '')
        self.client = app.test_client()

    def test_local_monogram_is_decorative_and_yields_to_an_image(self):
        mark = directory.monogram('a1', '「Ｋａ」編集部', '作者')
        self.assertEqual((mark['text'], mark['shape']), ('KA', 'press'))
        self.assertEqual(mark, directory.monogram('a1', 'Ka編輯部', '作者'))
        self.assertEqual(directory.monogram('a1', '白鳳', '作者')['text'], '白')
        self.assertEqual(directory.monogram('a1', '<&>', '作者')['text'], '文')
        self.assertEqual(directory.monogram('g1', '出版社', '社團')['shape'], 'circle')
        for path in ('/creators?who=a1', '/creators?q=Alpha&density=list'):
            html = self.client.get(path).get_data(as_text=True)
            self.assertIn('<svg class="cd-face"', html)
            self.assertIn('viewBox="0 0 100 100" aria-hidden="true"', html)
            self.assertNotIn('/creators/a1/portrait', html)
        self.add_candidates()
        page = self.client.get('/creators?q=Alpha').get_data(as_text=True)
        self.assertIn('/creators/a1/portrait', page)
        self.assertNotIn('<svg class="cd-face"', page)
        self.assertEqual(self.decision('reject').status_code, 303)
        page = self.client.get('/creators?q=Alpha').get_data(as_text=True)
        self.assertNotIn('/creators/a1/portrait', page)
        self.assertIn('<svg class="cd-face"', page)

    def test_missing_authors_without_review_metadata(self):
        page = self.client.get('/creators/review?tab=missing').get_data(as_text=True)
        self.assertIn('who=a1', page)
        self.assertIn('who=a2', page)
        self.assertNotIn('who=g1', page)

    def test_retired_author_links_require_a_visible_merged_credit(self):
        data = directory.catalog()
        data['profiles']['a1']['ids'] = [1, 3]
        data['original'].update({'2': 'a1', '3': 'a1', '4': 'a1'})
        with patch.object(directory, 'catalog', return_value=data):
            result = self.client.get('/creators?who=a3&density=list')
            self.assertEqual(result.status_code, 302)
            self.assertTrue(result.location.endswith('/creators?who=a1&density=list'))
            self.assertEqual(self.client.get(result.location).status_code, 200)
            self.assertEqual(self.client.get('/creators?who=a2').status_code, 200)
            for key in ('g3', 'a4', 'a99'):
                self.assertEqual(self.client.get('/creators?who=' + key).status_code, 404)
            self.visible.clear()
            self.assertEqual(self.client.get('/creators?who=a3').status_code, 404)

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

    def add_candidates(self, ref='original', fmt='WEBP'):
        pic = BytesIO()
        Image.new('RGB', (80, 80), 'red' if ref == 'original' else 'blue').save(pic, fmt)
        with closing(sqlite3.connect(self.path)) as cx, cx:
            profiles = json.loads(cx.execute("SELECT value FROM directory WHERE key='profiles'").fetchone()[0])
            profiles['a1'].update(image=ref, candidate=True, review=dict(
                status='suggested', face=ref, banner=ref, url='javascript:invalid', source='Site'))
            profiles['a2'].update(review=dict(status='suspect', face=ref, alternative=ref))
            cx.execute("UPDATE directory SET value=? WHERE key='profiles'", (json.dumps(profiles),))
            cx.execute('CREATE TABLE IF NOT EXISTS photos(hash TEXT PRIMARY KEY, mime TEXT, image BLOB)')
            cx.execute('INSERT INTO photos VALUES (?,?,?)', (ref, Image.MIME[fmt], pic.getvalue()))
        directory.snapshot.cache_clear()

    def decision(self, action, key='a1', tab='portraits', **kw):
        from cps.creator_review import revision
        row = directory.catalog()['profiles'][key]
        values = dict(key=key, revision=revision(key, row), action=action)
        values.update(kw)
        return self.client.post('/creators/review?tab=' + tab, data=values)

    def test_imported_formats_do_not_expand_upload_permissions(self):
        import pillow_avif  # noqa: F401
        for fmt in ('GIF', 'AVIF'):
            with self.subTest(fmt=fmt):
                self.add_candidates(fmt, fmt)
                pic = self.client.get('/creators/review/a1/face')
                self.assertEqual(pic.mimetype, Image.MIME[fmt])
                self.assertEqual(self.decision('replace', face=(BytesIO(pic.data), 'photo.' + fmt)).status_code, 400)
                self.assertEqual(self.decision('accept').status_code, 303)
                self.assertEqual(self.decision('undo', tab='history').status_code, 303)
                self.assertEqual(self.decision('replace', 'a2').status_code, 303)
                self.assertEqual(self.decision('undo', 'a2', tab='history').status_code, 303)
                self.assertEqual(self.decision('banner', tab='banners', strategy='native').status_code, 303)
                self.assertEqual(self.decision('undo', tab='history').status_code, 303)

    def test_review_guards_and_undo(self):
        from cps.creator_review import revision
        self.add_candidates()
        stale = revision('a1', directory.catalog()['profiles']['a1'])
        for query in ('', '?density=list', '?tab=banners', '?tab=missing', '?tab=history'):
            response = self.client.get('/creators/review' + query)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(b'javascript:', response.data)
            self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(self.decision('skip').status_code, 303)
        self.assertEqual(self.decision('accept', 'a2').status_code, 400)
        self.assertFalse(directory.sidecar('edits').exists())
        self.assertEqual(self.decision('accept').status_code, 303)
        self.assertEqual(self.decision('reject', tab='history', revision=stale).status_code, 409)
        accepted = self.client.get('/creators/a1/portrait').data
        self.assertTrue(accepted.startswith(b'\xff\xd8'))
        self.add_candidates('new')
        self.assertEqual(accepted, self.client.get('/creators/a1/portrait').data)
        self.assertNotIn(b'who=a1', self.client.get('/creators/review').data)
        self.assertEqual(self.decision('undo', tab='history').status_code, 303)
        self.assertEqual(self.decision('reject').status_code, 303)
        self.assertEqual(self.client.get('/creators/a1/portrait').status_code, 404)
        self.assertEqual(self.decision('replace', 'a2').status_code, 303)
        self.assertEqual(self.client.get('/creators/a2/portrait').status_code, 200)
        self.user.role_admin = lambda: False
        self.assertEqual(self.client.get('/creators/review').status_code, 403)
        self.assertEqual(self.client.get('/creators/review/a1/face').status_code, 403)
        self.assertEqual(self.decision('undo', tab='history').status_code, 403)
        self.user.role_admin = lambda: True
        self.visible.clear()
        self.assertEqual(self.client.get('/creators/review/a1/face').status_code, 404)
        self.assertEqual(self.decision('undo', tab='history').status_code, 404)

    def test_banner_visibility_and_manual_priority(self):
        self.add_candidates()
        path = '/creators/a1/banner?variant='
        with closing(sqlite3.connect(directory.sidecar('banners'))) as cx, cx:
            cx.execute('CREATE TABLE banners(key, sources, mode, desktop, mobile, requested_mode, requested_book)')
            cx.execute("INSERT INTO banners VALUES ('a1',?, 'single', ?, ?, 'auto', NULL)",
                       (json.dumps({'1': 'x', '2': 'hidden'}), b'wide', b'small'))
            cx.commit()
            self.assertEqual(self.client.get(path + 'desktop').status_code, 404)
            cx.execute('UPDATE banners SET sources=?', (json.dumps({'1': 'wrong'}),))
            cx.commit()
            self.assertEqual(self.client.get(path + 'desktop').status_code, 404)
            cx.execute('UPDATE banners SET sources=?', (json.dumps({'1': 'x'}),))
        self.assertEqual(self.client.get(path + 'mobile').data, b'small')
        self.assertEqual(self.client.get(path + 'desktop').data, b'wide')
        self.assertEqual(self.client.get(path + 'other').status_code, 404)
        for density in ('', '&density=list'):
            html = self.client.get('/creators?who=a1' + density).get_data(as_text=True)
            self.assertIn('cd-art cd-smart', html)
            self.assertIn(path + 'mobile', html)
            self.assertIn(path + 'desktop', html)
        review = self.client.get('/creators/review?tab=banners&who=a1').get_data(as_text=True)
        self.assertIn('value="auto" selected>自動混合', review)
        self.assertIn('value="collage">多封面拼接', review)
        self.assertEqual(self.decision('banner', tab='banners', strategy='single', book_id=2).status_code, 400)
        self.assertEqual(self.decision('banner', tab='banners', strategy='native').status_code, 303)
        self.assertEqual(self.client.get(path + 'desktop').status_code, 404)
        self.assertNotIn(b'cd-smart', self.client.get('/creators?who=a1').data)
        native = self.client.get('/creators/a1/banner').data
        self.assertTrue(native.startswith(b'\xff\xd8'))
        self.assertEqual(self.decision('reject').status_code, 303)
        self.assertEqual(self.client.get('/creators/a1/banner').data, native)
        self.assertEqual(self.decision('undo', tab='history').status_code, 303)
        self.assertEqual(self.client.get('/creators/a1/banner').data, native)

    def test_profile_sources_are_direct_and_distinct(self):
        row = dict(primary=[['X', 'https://twitter.com/Example']],
                   urls=[['https://x.com/example/', '候選'], ['https://www.pixiv.net/member.php?id=123', '候選'],
                         ['https://www.pixiv.net/users/123', '候選'], ['https://sample.fanbox.cc/', '候選'],
                         ['https://www.plurk.com/author', '個人頁'], ['https://example.org/articles', '參考'],
                         ['https://bad@www.pixiv.net/users/123', '個人頁'], ['javascript:unsafe', '候選']])
        primary, other = directory.source_links(row)
        self.assertEqual([name for name, _ in primary], ['Pixiv', 'FANBOX', 'X', 'Plurk'])
        self.assertEqual(other, [('https://example.org/articles', '參考')])
        html = self.client.get('/creators?who=a1').get_data(as_text=True)
        for text in ['候選', '頭像審核', '設定橫幅', '編輯作者資料', 'csrf_token']:
            self.assertNotIn(text, html)

    def test_profile_without_artwork_can_still_edit_portrait_and_aliases(self):
        directory.catalog()['profiles']['a1']['skip_banner'] = True
        html = self.client.get('/creators/review?tab=banners&who=a1').get_data(as_text=True)
        for field in ['/creators/a1/edit', 'name="face"', 'name="aliases"']:
            self.assertIn(field, html)
        for field in ['name="banner"', 'name="background"', '儲存橫幅設定']:
            self.assertNotIn(field, html)
        edit = '/creators/a1/edit'
        self.assertEqual(self.client.post(edit, data=dict(revision='', background_mode='hide')).status_code, 400)
        form = dict(revision='', aliases='Writer', face_mode='hide')
        self.assertEqual(self.client.post(edit, data=form).status_code, 303)
        self.assertEqual(directory.matches('Writer'), [('a1', 'A')])
        self.assertEqual(directory.catalog()['profiles']['a1']['decision'], 'hidden')

    def test_responsive_background_permissions_and_overrides(self):
        endpoint = '/creators/a1/banner?variant=background-'
        path = directory.sidecar('backdrops')
        with closing(sqlite3.connect(path)) as cx, cx:
            cx.execute('CREATE TABLE backdrops(key, fingerprint, sources, desktop, tablet, mobile, '
                       'mode, requested_mode, requested_book, native)')
            cx.execute("INSERT INTO backdrops VALUES ('a1','v1',?,?,?,?, 'cover','auto',NULL,NULL)",
                       (json.dumps({'1': 'x'}), b'desktop', b'tablet', b'mobile'))
        for size in ['desktop', 'tablet', 'mobile']:
            pic = self.client.get(endpoint + size)
            self.assertEqual(pic.data, size.encode())
            self.assertEqual(pic.mimetype, 'image/webp')
            self.assertEqual(self.client.get(endpoint + size, headers={'If-None-Match': pic.headers['ETag']}).status_code, 304)
        self.assertEqual(self.client.get(endpoint + 'bogus').status_code, 404)
        review = self.client.get('/creators/review?tab=banners&who=a1').get_data(as_text=True)
        self.assertIn('name="background"', review)
        self.assertIn('name="aliases"', review)
        self.visible.clear()
        self.assertEqual(self.client.get(endpoint + 'desktop').status_code, 404)
        self.visible[1] = 'Book'
        with closing(sqlite3.connect(path)) as cx, cx:
            cx.execute('UPDATE backdrops SET sources=?', (json.dumps({'1': 'old'}),))
        self.assertEqual(self.client.get(endpoint + 'desktop').status_code, 404)
        image = BytesIO()
        Image.new('RGB', (80, 60)).save(image, 'PNG')
        image.seek(0)
        edit = '/creators/a1/edit'
        self.assertEqual(self.client.post(edit, data=dict(revision='', background=(image, 'bg.png'))).status_code, 303)
        manual = self.client.get(endpoint + 'desktop').data
        self.assertTrue(manual.startswith(b'\xff\xd8'))
        self.assertEqual(self.client.post(edit, data=dict(revision='', background_mode='hide')).status_code, 409)
        self.assertEqual(self.decision('banner', tab='banners', strategy='none').status_code, 303)
        self.assertEqual(self.client.get(endpoint + 'tablet').data, manual)
        self.assertEqual(self.decision('undo', tab='history').status_code, 303)
        with closing(sqlite3.connect(path)) as cx, cx:
            cx.execute('UPDATE backdrops SET sources=?, desktop=?', (json.dumps({'1': 'x'}), b'new'))
        self.assertEqual(self.client.get(endpoint + 'desktop').data, manual)
        for mode, expected in [('hide', 404), ('reset', 200)]:
            revision = directory.catalog()['profiles']['a1']['revision']
            self.assertEqual(self.client.post(edit, data=dict(revision=revision, background_mode=mode)).status_code, 303)
            self.assertEqual(self.client.get(endpoint + 'desktop').status_code, expected)
        self.assertEqual(self.client.get(endpoint + 'desktop').data, b'new')
        with closing(sqlite3.connect(path)) as cx, cx:
            cx.execute("UPDATE backdrops SET mode='spread'")
        self.user.role_viewer = lambda: False
        self.assertEqual(self.client.get(endpoint + 'desktop').status_code, 404)
        self.user.role_viewer = lambda: True
        with patch('cps.config', SimpleNamespace(config_content_thumbs_enabled=False)):
            self.assertEqual(self.client.get(endpoint + 'desktop').status_code, 404)
        with patch('cps.config', SimpleNamespace(config_content_thumbs_enabled=True)):
            self.assertEqual(self.client.get(endpoint + 'desktop').data, b'new')

    def test_history_restores_manual_fields_in_order_and_rejects_stale_edits(self):
        def row():
            return directory.catalog()['profiles']['a1']

        first = directory.save_edit('a1', '', dict(aliases='["A1"]', background=b'', face=b'one'))
        second = directory.save_edit('a1', first, dict(aliases='["A2"]', background=None, face=b''))
        self.assertEqual(self.decision('undo', tab='history').status_code, 303)
        self.assertEqual((row()['aliases'], row()['background'], row()['image']), (['A1'], 'hidden', 'manual'))
        self.assertEqual(self.client.post('/creators/a1/edit', data=dict(
            revision=second, aliases='stale')).status_code, 409)
        self.assertEqual(self.decision('undo', tab='history').status_code, 303)
        self.assertEqual(row()['aliases'], ['Alpha'])
        self.assertNotIn('background', row())
        self.assertFalse(row()['can_undo'])

    def test_legacy_review_is_still_reversible_after_a_new_edit(self):
        token = directory.save_edit('a1', '', dict(decision='accepted', face=b'one'))
        with closing(sqlite3.connect(directory.sidecar('edits'))) as cx, cx:
            cx.execute("DELETE FROM edit_history")
            cx.execute("INSERT INTO creator_undo(key,face,decision) VALUES('a1',X'', 'rejected')")
        directory.save_edit('a1', token, dict(aliases='["Alias"]'))
        for expected in ('accepted', 'rejected'):
            self.assertEqual(self.decision('undo', tab='history').status_code, 303)
            self.assertEqual(directory.catalog()['profiles']['a1']['decision'], expected)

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
