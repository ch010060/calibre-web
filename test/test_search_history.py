"""Account isolation and explicit search intent with synthetic SQLite books."""
from unittest import TestCase
from unittest.mock import patch

from flask import get_flashed_messages
from sqlalchemy import text

import test_library_query as fixture
from cps import search, search_history as history, ub


class HistoryTest(TestCase):
    def setUp(self):
        fixture.LibraryQueryTest.setUp(self)
        self.user = fixture.web.current_user
        self.app.secret_key = 'test-app'
        self.app.add_url_rule("/results", endpoint="web.books_list", view_func=self.results)
        self.app.add_url_rule("/book/<int:book_id>", endpoint="web.show_book")
        self.app.add_url_rule("/cover/<int:book_id>", endpoint="web.get_cover")
        self.app.register_blueprint(search.search)
        self.client = self.app.test_client()
        self.library.config.ai_search_enabled = True
        self.library.config.config_columns_to_ignore = ""
        with self.library.session.bind.begin() as con:
            con.execute(text("PRAGMA query_only=OFF"))
            for model in (ub.SearchPreference, ub.SearchHistory):
                model.__table__.create(con)
        for obj, attr in ((search, 'current_user'), (history, 'current_user')):
            self.replace(obj, attr, self.user)
        self.replace(search, "cover_version", return_value="1")
        self.replace(search.meili, 'is_enabled', return_value=True)
        self.kw = self.replace(search.meili, 'search', return_value={'hits': [{'id': i} for i in (8, 4, 3, 1, 2)]})
        self.ai = self.replace(search.meili, 'ai_hybrid_search', return_value=([4, 3, 1, 2], 4))
        self.replace(ub, 'store_combo_ids')
        self.replace(search, '_ai_rerank_ids', side_effect=lambda term, ids: ids)
        self.replace(search, '_apply_external_rerank', side_effect=lambda term, ids: ids)
        self.replace(search, 'simple_search', search.simple_search.__wrapped__)
        self.app.view_functions['search.simple_search'] = search.simple_search

    def replace(self, obj, attr, *args, **kwargs):
        mocked = patch.object(obj, attr, *args, **kwargs)
        self.addCleanup(mocked.stop)
        return mocked.start()

    def results(self):
        from flask import request
        ctx = search.render_search_results(request.args["query"], 0, None, 10)
        return dict(count=ctx["result_count"], warnings=get_flashed_messages(),
                    active_ai=ctx["active_ai"], ai_available=ctx["ai_available"])

    def submit(self, query, ai=False):
        data = dict(query=query, ai='1' if ai else '')
        r = self.client.post('/search', data=data, follow_redirects=True)
        self.assertEqual(200, r.status_code)
        return r.json

    def state(self):
        r = self.client.get('/ajax/search-history')
        self.assertTrue(r.cache_control.no_store)
        return r.json

    def test_default_submission_explicit_keyword_and_legacy_bookmarks(self):
        term = 'sky & sea'
        result = self.client.post('/search', data={'query': term}, follow_redirects=True)
        self.assertTrue(result.json['active_ai'])
        self.assertEqual(self.state()['items'][0]['mode'], 'ai')
        result = self.client.post('/search', data={'query': term, 'ai': '0'}, follow_redirects=True)
        self.assertFalse(result.json['active_ai'])
        self.assertTrue(result.json['ai_available'])
        self.assertEqual([r['mode'] for r in self.state()['items']], ['keyword', 'ai'])
        result = self.client.get('/search', query_string={'query': term}, follow_redirects=True)
        self.assertFalse(result.json['active_ai'])
        self.ai.assert_called_once()
        self.library.config.ai_search_enabled = False
        result = self.client.post('/search', data={'query': term}, follow_redirects=True)
        self.assertFalse(result.json['ai_available'])
        self.assertFalse(result.json['warnings'])
        self.ai.assert_called_once()

    def test_partial_and_failed_hybrid_preserve_available_results_without_writing_history(self):
        def partial(term, status):
            status['degraded'] = True
            return [4], 1

        for failure, count, active in ((partial, 1, True), (TimeoutError(), 4, False)):
            self.ai.side_effect = failure
            result = self.submit('sea', ai=True)
            self.assertEqual(result['count'], count)
            self.assertEqual(result['active_ai'], active)
            self.assertTrue(result['ai_available'])
            self.assertEqual(len(result['warnings']), 1)
            self.assertFalse(self.state()['items'])
        search._ai_rerank_ids.assert_called_once()

    def test_index_unavailable_uses_sql_once_and_recovers_without_polluting_history(self):
        def unavailable(term, status):
            status['degraded'] = True
            return [], 0

        self.user.locale = 'zh_Hant_TW'
        self.ai.side_effect = unavailable
        with patch.object(self.library, 'get_search_results', wraps=self.library.get_search_results) as sql:
            result = self.submit('海', ai=True)
            self.assertFalse(result['active_ai'])
            self.assertIn('內建搜尋', result['warnings'][0])
            self.assertEqual(result['count'], 7)
            sql.assert_called_once()
            self.kw.assert_not_called()
        self.kw.return_value = None
        self.assertIn('內建搜尋', self.submit('海')['warnings'][0])
        self.assertFalse(self.state()['items'])
        self.ai.side_effect = None
        self.assertTrue(self.submit('海', ai=True)['active_ai'])
        self.assertEqual([r['mode'] for r in self.state()['items']], ['ai'])

    def test_modes_recent_first_and_no_resurrection(self):
        self.submit('  sea 空  ')
        self.submit('sea 空', ai=True)
        self.submit('sea 空')
        records = self.state()['items']
        self.assertEqual([(r['query'], r['mode'], r['count']) for r in records],
                         [('sea 空', 'keyword', 4), ('sea 空', 'ai', 4)])
        self.client.delete('/ajax/search-history/{}'.format(records[0]['id']))
        self.client.get('/search?query=sea%20空', follow_redirects=True)
        self.client.get('/results?query=sea%20空')
        self.assertEqual(self.state()['items'], records[1:])
        self.client.delete('/ajax/search-history')
        self.assertFalse(self.state()['items'])

    def test_recent_bound_and_private_preferences(self):
        for i in range(52):
            with self.app.test_request_context():
                history.record(str(i), "keyword", 0, [])
        rows = self.state()['items']
        self.assertEqual([r['query'] for r in rows], [str(i) for i in reversed(range(2, 52))])
        other = self.app.test_client()
        self.user.id = 9
        self.assertFalse(other.get('/ajax/search-history').json['items'])
        other.delete('/ajax/search-history/{}'.format(rows[0]['id']))
        self.assertEqual(other.get('/ajax/search-history/{}/preview'.format(rows[0]['id'])).status_code, 404)
        other.delete('/ajax/search-history')
        other.post('/ajax/search-history', json={'enabled': False})
        self.submit('ignored')
        self.assertFalse(self.state()['enabled'])
        other.post('/ajax/search-history', json={'enabled': True})
        self.assertFalse(self.state()['items'])
        self.user.id = 7
        self.assertEqual(self.state()['items'], rows)
        self.assertTrue(self.state()['enabled'])

    def test_preview_live_visibility_uuid_and_no_search(self):
        self.submit('sea')
        url = '/ajax/search-history/{}/preview'.format(self.state()['items'][0]['id'])
        self.kw.reset_mock()
        self.assertEqual([b['id'] for b in self.client.get(url).json['books']], [4, 3, 1])
        with self.library.session.bind.begin() as con:
            con.execute(text("UPDATE books SET uuid='replacement' WHERE id=4"))
            con.execute(text("DELETE FROM books WHERE id=3"))
        self.library.session.expire_all()
        self.assertEqual([b['id'] for b in self.client.get(url).json['books']], [1])
        self.user.list_denied_tags = lambda: ['水_%']
        self.assertEqual(self.client.get(url).json['books'], [])
        self.client.post('/ajax/search-history', json={'previews': False})
        self.assertEqual(self.client.get(url).status_code, 404)
        self.kw.assert_not_called()
        self.ai.assert_not_called()

    def test_reject_invalid_preferences_anonymous_and_blank(self):
        for data in ({}, {'enabled': 1}, {'user_id': 8}, ['invalid']):
            self.assertEqual(self.client.post('/ajax/search-history', json=data).status_code, 400)
        with self.app.test_request_context('/ajax/suggest?q=%20'):
            self.assertEqual(search.suggest.__wrapped__().json, {'suggestions': []})
        self.kw.assert_not_called()
        self.user.is_anonymous = True
        for method in ('get', 'delete', 'post'):
            self.assertEqual(getattr(self.client, method)('/ajax/search-history').status_code, 403)

    def test_zero_hits_and_degraded_search(self):
        self.kw.return_value = {'hits': []}
        self.assertEqual(self.submit('no matches')['count'], 0)
        self.kw.return_value = None
        self.submit('offline')
        self.library.config.ai_search_enabled = False
        self.assertTrue(self.submit('unavailable', ai=True)['warnings'])
        self.assertEqual([r['query'] for r in self.state()['items']], ['no matches'])

    def test_history_database_failure_does_not_break_search(self):
        with patch.object(history, '_ensure_preference', side_effect=RuntimeError):
            self.assertEqual(self.submit('test')['count'], 4)
        self.assertFalse(self.state()['items'])
