import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import requests
from PIL import Image

from scripts import creator_pixiv as pixiv


def image(width, height):
    img = Image.new('RGB', (width, height))
    img.paste('white', (0, 0, width // 2, height))
    out = BytesIO()
    img.save(out, 'PNG')
    return out.getvalue()


def profile(uid):
    return dict(kind='作者', name='Artist ' + uid, books=[1], primary=[
        ['Pixiv', 'https://www.pixiv.net/users/' + uid]], urls=[], review={'status': 'missing'})


class PixivTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.catalog = self.root / 'creators.v2.db'
        self.edits = self.root / 'creators.edits.db'
        self.cache = self.root / 'creators.pixiv.db'
        self.cache.touch()
        self.rows = {'a1': profile('87')}
        with closing(sqlite3.connect(self.root / 'metadata.db')) as cx, cx:
            cx.execute('CREATE TABLE books(id INTEGER, uuid TEXT)')
            cx.execute("INSERT INTO books VALUES(1,'live')")
        with closing(sqlite3.connect(self.catalog)) as cx, cx:
            cx.execute('CREATE TABLE directory(key TEXT PRIMARY KEY,value TEXT)')
            cx.execute('CREATE TABLE photos(hash TEXT PRIMARY KEY,mime TEXT,image BLOB)')
            cx.execute('INSERT INTO directory VALUES(?,?)', ('books', json.dumps({'1': {'uuid': 'live'}})))
        self.store()
        self.user = dict(userId='87', name='Artist 87',
                         imageBig='https://i.pximg.net/user-profile/img/2024/02/01/08/02/13/15623_ffe90_170.jpg',
                         background={'url': 'https://i.pximg.net/c/1920x960_80_a2_g5/background/img/'
                                            '2022/09/23/00/00/00/87_cdef.jpg'})
        self.calls = []
        mock = patch.object(requests.Session, 'get', autospec=True, side_effect=self.request)
        mock.start()
        self.addCleanup(mock.stop)
        delay = patch.object(pixiv.time, 'sleep')
        delay.start()
        self.addCleanup(delay.stop)

    def store(self):
        with closing(sqlite3.connect(self.catalog)) as cx, cx:
            cx.execute('INSERT OR REPLACE INTO directory VALUES(?,?)', ('profiles', json.dumps(self.rows)))

    def request(self, session, url, **kwargs):
        self.assertEqual(session.headers['Referer'], 'https://www.pixiv.net/')
        self.assertIn('Calibre-Web', session.headers['User-Agent'])
        self.assertFalse(kwargs['allow_redirects'])
        self.assertFalse(session.trust_env)
        self.calls.append(url)
        response = requests.Response()
        response.status_code = 200
        response._content_consumed = True
        if '/ajax/user/' in url:
            response._content = json.dumps(dict(body=self.user)).encode()
        elif url == self.user['imageBig']:
            response._content = image(170, 170)
        elif url == self.user['background']['url']:
            response._content = image(1200, 400)
        else:
            self.fail('Unexpected download')
        return response

    def run_job(self, **params):
        return pixiv.refresh_creator_pixiv(self.catalog, self.root, self.edits, self.cache, **params)

    def test_paused_account_is_not_put_on_cooldown(self):
        self.assertEqual(self.run_job(pause=lambda: 'paused')['checked'], 0)
        self.assertEqual(self.run_job()['written'], 1)

    def test_fill_and_replay(self):
        self.assertEqual(self.run_job(), dict(written=1, checked=1, portraits=1, banners=1, failed=0))
        with pixiv.read_only(self.catalog) as cx:
            row = json.loads(cx.execute("SELECT value FROM directory WHERE key='profiles'").fetchone()[0])['a1']
            self.assertEqual(row['review']['status'], 'accepted')
            self.assertEqual({i for i, in cx.execute('SELECT hash FROM photos')}, {row['image'], row['banner']})
        before = self.catalog.stat().st_mtime_ns
        self.assertEqual(self.run_job()['checked'], 0)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.catalog.stat().st_mtime_ns, before)

    def test_banner_not_found_keeps_portrait(self):
        response = requests.Response()
        response.status_code = 404
        with patch.object(pixiv, '_get', side_effect=[
                json.dumps(dict(body=self.user)).encode(), image(170, 170), requests.HTTPError(response=response)]):
            self.assertEqual(self.run_job(), dict(checked=1, written=1, portraits=1, banners=0, failed=1))
        self.assertEqual(self.run_job()['checked'], 0)

    def test_bad_portrait_keeps_banner_and_retries_only_portrait(self):
        with patch.object(pixiv, '_get', side_effect=[
                json.dumps(dict(body=self.user)).encode(), b'broken', image(1200, 400)]):
            self.assertEqual(self.run_job(), dict(checked=1, written=1, portraits=0, banners=1, failed=1))
        with patch.object(pixiv.time, 'time', return_value=pixiv.time.time() + 2 * 86400):
            self.assertEqual(self.run_job()['portraits'], 1)
        self.assertNotIn(self.user['background']['url'], self.calls)

    def test_throttled_banner_keeps_portrait_and_stops_batch(self):
        self.rows['a2'] = profile('88')
        self.store()
        response = requests.Response()
        response.status_code = 429
        with patch.object(pixiv, '_get', side_effect=[
                json.dumps(dict(body=self.user)).encode(), image(170, 170), requests.HTTPError(response=response)]):
            self.assertEqual(self.run_job(), dict(checked=1, written=1, portraits=1, banners=0, failed=1))
        self.assertEqual(self.run_job()['checked'], 0)

    def test_existing_image_preserved(self):
        self.rows['a1'].update(image='original', review={})
        self.store()
        self.assertEqual(self.run_job()['banners'], 1)
        self.assertNotIn(self.user['imageBig'], self.calls)
        with pixiv.read_only(self.catalog) as cx:
            row = json.loads(cx.execute("SELECT value FROM directory WHERE key='profiles'").fetchone()[0])['a1']
            self.assertEqual(row['image'], 'original')

    def test_negative_cache_and_unsafe_media(self):
        self.user.update(imageBig='https://i.pximg.net@invalid.example/user-profile/img/file.jpg')
        self.user['background']['url'] = self.user['background']['url'].replace('87_', '88_')
        self.assertEqual(self.run_job()['written'], 0)
        self.assertEqual(self.run_job()['checked'], 0)
        self.assertEqual(len(self.calls), 1)
        with patch.object(pixiv.time, 'time', return_value=pixiv.time.time() + 31 * 86400):
            self.user['name'] = 'Other artist'
            self.assertEqual(self.run_job()['written'], 0)
            self.assertEqual(len(self.calls), 2)

    def test_skip_ambiguous_inactive_and_unreviewed(self):
        self.rows.update(a2=profile('88'), a3=profile('89'), a4=profile('90'), a5=profile('91'),
                         a6=profile('92'), a7=profile('93'), a8=profile('94'), a9=profile('95'))
        self.rows['a2']['urls'] = [['https://www.pixiv.net/member.php?id=87', '歷史']]
        self.rows['a3']['urls'] = [['https://www.pixiv.net/en/users/94?lang=en', '候選']]
        self.rows['a4']['review']['status'] = 'suspect'
        self.rows['a5']['review']['status'] = 'rejected'
        self.rows['a6']['books'] = [7]
        self.rows['a7']['candidate'] = True
        self.rows['a9']['name'] = self.rows['a6']['name']
        self.store()
        self.assertEqual(self.run_job()['checked'], 0)
        self.assertFalse(self.calls)

    def test_concurrent_admin_hide_wins(self):
        def guard():
            if self.calls:
                with closing(sqlite3.connect(self.edits)) as cx, cx:
                    cx.execute('CREATE TABLE edits(key TEXT,face BLOB)')
                    cx.execute("INSERT INTO edits VALUES('a1',X'')")
        before = self.catalog.read_bytes()
        self.assertEqual(self.run_job(guard=guard)['written'], 0)
        self.assertEqual(self.catalog.read_bytes(), before)
        self.assertEqual(dict(pixiv._targets(self.rows, {1}, pixiv._protected(self.edits))), {})

    def test_cancel_and_restart(self):
        def cancel():
            if self.calls:
                raise RuntimeError('cancelled')
        before = self.catalog.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            self.run_job(guard=cancel)
        self.assertEqual(self.catalog.read_bytes(), before)
        self.assertEqual(self.run_job()['written'], 1)

    def test_private_background_and_default_portrait(self):
        self.user['background']['isPrivate'] = True
        self.user['imageBig'] = 'https://s.pximg.net/common/images/no_profile.png'
        self.assertEqual(self.run_job()['written'], 0)
        self.assertEqual(len(self.calls), 1)

    def test_earlier_failure_does_not_block_second_account(self):
        self.rows['a0'] = profile('86')
        self.store()
        with patch.object(pixiv, '_get', side_effect=[
                requests.ConnectionError(), json.dumps(dict(body=self.user)).encode(),
                image(170, 170), image(1200, 400)]):
            self.assertEqual(self.run_job(), dict(checked=2, written=1, portraits=1, banners=1, failed=1))

    def test_stale_catalog_prevents_publish(self):
        def replace():
            if self.calls:
                self.rows['a1']['image'] = 'newer'
                self.store()
        with self.assertRaisesRegex(ValueError, 'catalog changed'):
            self.run_job(guard=replace)
        with pixiv.read_only(self.catalog) as cx:
            self.assertEqual(json.loads(cx.execute("SELECT value FROM directory WHERE key='profiles'").fetchone()[0]),
                             self.rows)
            self.assertEqual(cx.execute('SELECT COUNT(*) FROM photos').fetchone()[0], 0)

    def test_cache_opt_in_and_cooldown(self):
        self.cache = self.root / 'missing.db'
        self.assertEqual(self.run_job()['checked'], 0)
        self.cache.symlink_to(self.catalog)
        self.assertEqual(self.run_job()['checked'], 0)
        self.cache = self.root / 'creators.pixiv.db'
        self.rows['a2'] = profile('88')
        self.store()
        response = requests.Response()
        response.status_code = 429
        with patch.object(requests.Session, 'get', side_effect=requests.HTTPError(response=response)):
            result = self.run_job()
        self.assertEqual((result['checked'], result['failed']), (1, 1))
        self.assertEqual(self.run_job()['checked'], 0)
        self.assertFalse(self.calls)


if __name__ == '__main__':
    unittest.main()
