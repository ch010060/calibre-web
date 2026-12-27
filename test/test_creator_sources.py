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

from scripts import creator_sources as sources
from scripts.maintenance_events import outcome


def art(width, height, color='white'):
    im = Image.new('RGB', (width, height))
    im.paste(color, (0, 0, width // 2, height))
    blob = BytesIO()
    im.save(blob, 'PNG')
    return blob.getvalue()


class CreatorSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.catalog = self.root / 'creators.v2.db'
        self.edits = self.root / 'creators.edits.db'
        self.state = self.root / 'state.db'
        self.row = dict(kind='作者', name='Artist', books=[1], image='old', banner='previous',
                        primary=[['Pixiv', 'https://www.pixiv.net/users/87'],
                                 ['FANBOX', 'https://artist.fanbox.cc/']], urls=[])
        with closing(sqlite3.connect(self.root / 'metadata.db')) as db, db:
            db.execute('CREATE TABLE books(id INTEGER, uuid TEXT)')
            db.execute("INSERT INTO books VALUES (1,'live')")
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute('CREATE TABLE directory(key TEXT PRIMARY KEY,value TEXT)')
            db.execute('CREATE TABLE photos(hash TEXT PRIMARY KEY,mime TEXT,image BLOB)')
            db.execute('INSERT INTO directory VALUES(?,?)', ('books', json.dumps({'1': {'uuid': 'live'}})))
            db.executemany("INSERT INTO photos VALUES(?,'image/png',?)",
                           [('old', art(120, 120, 'red')), ('previous', art(900, 300, 'red'))])
        self.store()
        base = 'https://pixiv.pximg.net/c/160x160_90_a2_g5/fanbox/public/images/'
        self.fan = dict(creatorId='artist', user=dict(name='Artist', userId='87',
                                                    iconUrl=base + 'user/87/icon/example.jpeg'),
                        coverImageUrl=base + 'creator/87/cover/example.jpeg')
        self.user = dict(userId='87', name='Artist',
                         imageBig='https://i.pximg.net/user-profile/img/2024/02/01/08/02/13/15623_ffe90_170.jpg',
                         background={'url': 'https://i.pximg.net/c/1920x960_80_a2_g5/background/img/'
                                            '2022/09/23/00/00/00/87_cdef.jpg'})
        self.calls = []
        for mock in [patch.object(sources.pixiv, '_get', side_effect=self.request),
                     patch.object(sources.time, 'sleep')]:
            mock.start()
            self.addCleanup(mock.stop)

    def store(self):
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute('INSERT OR REPLACE INTO directory VALUES(?,?)', ('profiles', json.dumps({'a1': self.row})))

    def request(self, session, url, maximum):
        self.calls.append(url)
        self.assertFalse(session.trust_env)
        with closing(sqlite3.connect(self.state, timeout=0)) as db:
            db.execute('BEGIN IMMEDIATE')
            db.rollback()
        if 'fanbox' in url:
            self.assertEqual(session.headers['Origin'], 'https://www.fanbox.cc')
            if 'creator.get' in url:
                return json.dumps(dict(body=self.fan)).encode()
        else:
            self.assertEqual(session.headers['Referer'], 'https://www.pixiv.net/')
            self.assertNotIn('Origin', session.headers)
            if 'ajax/user' in url:
                return json.dumps(dict(body=self.user)).encode()
        return art(1200, 400) if '/cover/' in url or '/background/' in url else art(170, 170)

    def job(self, **kwargs):
        return sources.refresh_sources(self.catalog, self.root, self.edits, self.state, **kwargs)

    def test_pause_between_accounts_does_not_lease_the_next_one(self):
        report = self.job(pause=lambda: 'paused' if self.calls else None)
        self.assertEqual((report['paused'], report['checked']), ('paused', 1))
        self.assertEqual(self.job()['checked'], 1)

    def test_cooldown_and_shared_art(self):
        before = self.catalog.read_bytes()
        self.assertEqual(self.job(key='unknown')['checked'], 0)
        self.assertEqual(self.job(key='a1')['staged'], 4)
        self.assertEqual(self.job()['checked'], 0)
        self.assertEqual(len(self.calls), 6)
        with closing(sqlite3.connect(self.state)) as db, db:
            self.assertEqual(db.execute('SELECT count(*) FROM source_photos').fetchone(), (2,))
            db.execute('UPDATE source_checks SET after_time=0')
        self.assertEqual(self.job()['unchanged'], 2)
        self.assertEqual(len(self.calls), 8)  # refreshed profiles, no media downloads
        self.assertEqual(before, self.catalog.read_bytes())

    def test_downgrade_and_resized_copy(self):
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("UPDATE photos SET image=? WHERE hash='old'", (art(200, 200, 'red'),))
            db.execute("UPDATE photos SET image=? WHERE hash='previous'", (art(800, 300),))
        self.assertEqual(self.job()['unchanged'], 2)

    def test_missing_pixiv_owned_separately_and_untrusted_url(self):
        self.row['image'] = ''
        self.store()
        self.fan['coverImageUrl'] = 'https://pixiv.pximg.net/fanbox/public/images/creator/88/cover/other.jpg'
        self.assertEqual(self.job()['staged'], 1)
        self.assertEqual(len(self.calls), 2)
        with sources.read_only(self.state) as db:
            self.assertEqual(db.execute('SELECT site,quality FROM source_candidates').fetchall(),
                             [('FANBOX', 'missing')])

    def test_ambiguous_owner_and_account_mismatch(self):
        rows = {'a1': self.row, 'a2': self.row}
        self.assertFalse(list(sources._targets(rows, {1}, set())))
        self.assertFalse(list(sources._targets({'a1': self.row}, set(), set())))
        self.fan['user']['userId'] = '88'
        self.user['name'] = 'Someone else'
        report = self.job()
        self.assertEqual((report['identity'], report['failed'], report['staged']), (2, 0, 0))
        self.assertEqual(outcome({'sources': report}), 'ok')
        with closing(sqlite3.connect(self.state)) as db, db:
            self.assertEqual(db.execute("SELECT status,after_time-checked FROM source_checks").fetchall(),
                             [('identity', 30 * 86400)] * 2)
            db.execute('UPDATE source_checks SET after_time=0')
        self.assertEqual(self.job(retry_only=True)['checked'], 0)
        self.assertEqual(len(self.calls), 2)

    def test_retry_only_contacts_due_failed_accounts(self):
        with patch.object(sources.pixiv, '_get', side_effect=requests.ConnectionError()):
            self.assertEqual(outcome({'sources': self.job(limit=1)}), 'partial')
        self.assertEqual(self.job(retry_only=True)['checked'], 0)
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute('UPDATE source_checks SET after_time=0')
        self.assertEqual(self.job(retry_only=True)['checked'], 1)
        self.assertTrue(all('fanbox' in u for u in self.calls))
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute('UPDATE source_checks SET after_time=0')
        self.assertEqual(self.job(retry_only=True)['checked'], 0)
        self.assertEqual(self.job()['checked'], 2)

    def test_protect_concurrent_edit_and_prune(self):
        self.assertEqual(self.job(limit=1)['staged'], 2)
        self.calls.clear()

        def edit():
            if self.calls:
                with closing(sqlite3.connect(self.edits)) as db, db:
                    db.execute('CREATE TABLE banner_choices(key TEXT)')
                    db.execute("INSERT INTO banner_choices VALUES('a1')")

        self.assertEqual(self.job(guard=edit)['protected'], 1)
        self.assertEqual(self.job()['checked'], 0)
        with sources.read_only(self.state) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM source_photos').fetchone(), (0,))

    def test_retry_leaves_unrelated_cleanup_to_daily(self):
        self.assertEqual(self.job(limit=1)['staged'], 2)
        with closing(sqlite3.connect(self.edits)) as db, db:
            db.execute('CREATE TABLE banner_choices(key TEXT)')
            db.execute("INSERT INTO banner_choices VALUES('a1')")
        self.assertEqual(self.job(retry_only=True)['checked'], 0)
        with sources.read_only(self.state) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM source_candidates').fetchone(), (2,))
            self.assertEqual(db.execute('SELECT count(*) FROM source_photos').fetchone(), (2,))
        self.assertEqual(self.job()['checked'], 0)
        with sources.read_only(self.state) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM source_photos').fetchone(), (0,))

    def test_cancel_and_state_safety(self):
        def cancel():
            raise ValueError('stop')

        with self.assertRaises(ValueError):
            sources.refresh_sources(self.catalog, self.root, self.edits, self.catalog)
        with self.assertRaisesRegex(ValueError, 'stop'):
            self.job(guard=cancel)
        self.assertFalse(self.calls)

    def test_missing_account_prunes_art_and_respects_pixiv_cache(self):
        with closing(sqlite3.connect(self.root / 'creators.pixiv.db')) as db, db:
            db.execute('CREATE TABLE retry(uid TEXT PRIMARY KEY, after_time INTEGER)')
            db.execute("INSERT INTO retry VALUES('87',4102444800)")
        self.assertEqual(self.job()['checked'], 1)
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute('UPDATE source_checks SET after_time=0')
        response = requests.Response()
        response.status_code = 404
        with patch.object(sources.pixiv, '_get', side_effect=requests.HTTPError(response=response)):
            self.assertEqual(self.job()['failed'], 1)
        with sources.read_only(self.state) as db:
            self.assertFalse(db.execute('SELECT hash FROM source_photos').fetchall())
            self.assertFalse(db.execute('SELECT key FROM source_candidates').fetchall())

    def test_partial_error_retries_failed_field_only(self):
        def fail_banner(session, url, maximum):
            if '/cover/' in url:
                raise requests.ConnectionError()
            return self.request(session, url, maximum)

        self.row['primary'] = self.row['primary'][1:]
        self.store()
        with patch.object(sources.pixiv, '_get', side_effect=fail_banner):
            result = self.job()
        self.assertEqual((result['failed'], result['staged']), (1, 1))
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute('UPDATE source_checks SET after_time=0')
        self.calls.clear()
        self.assertEqual(self.job()['staged'], 1)
        self.assertEqual(len(self.calls), 2)
        self.assertIn('/cover/', self.calls[-1])

    def test_rate_limit_and_other_source_fallback(self):
        response = requests.Response()
        response.status_code = 429
        with patch.object(sources.pixiv, '_get', side_effect=requests.HTTPError(response=response)):
            self.assertEqual(self.job(limit=1)['failed'], 1)
        self.assertEqual(self.job()['staged'], 2)
        self.assertTrue(all('fanbox' not in u for u in self.calls))


if __name__ == '__main__':
    unittest.main()
