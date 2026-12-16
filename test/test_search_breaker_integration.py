"""Run the real Flask search paths against synthetic SQLite and isolated HTTP responses."""
import errno
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

import test_search_history as fixture
from cps import search, search_breaker, search_cache, search_meilisearch as engine, search_warmup


class SearchBreakerIntegrationTest(TestCase):
    def setUp(self):
        # Reuse the account and visibility fixture but restore the real search clients.
        keyword, hybrid, enabled = engine.search, engine.ai_hybrid_search, engine.is_enabled
        self.case = fixture.HistoryTest()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        replace = self.case.replace
        replace(engine, 'search', keyword)
        replace(engine, 'ai_hybrid_search', hybrid)
        replace(engine, 'is_enabled', enabled)
        replace(engine, '_last_semantic_at', None)
        self.config = self.case.library.config
        self.config.config_meilisearch_enabled = True
        # Distinct process-local circuit keys even when rerunning this suite in one worker.
        scope = uuid4().hex
        self.config.config_meilisearch_host = 'http://' + scope + '.invalid'
        self.config.config_meilisearch_index = 'books'
        self.config.ai_embeddings_model = 'example-' + scope
        self.config.ai_embeddings_url = 'http://model.invalid/api/embed'
        self.config.ai_timeout_ms = 5000
        replace(engine, 'app_config', self.config)
        self.clock = replace(search_breaker, 'monotonic', return_value=1000.0)
        self.warm = replace(search_warmup, 'warm_async')
        self.render = replace(search, 'render_title_template', wraps=search.render_title_template)
        self.addCleanup(search_cache.clear)
        self.events = []
        self.fault = None
        self.cold = False
        # Capture even unexpected requests so no network traffic can leave the test.
        replace(engine.requests.Session, 'request', side_effect=self.respond)

    def respond(self, method, url, **kwargs):
        payload = kwargs.get('json', {})
        timeout = kwargs.get('timeout')
        if url == self.config.ai_embeddings_url:
            kind = 'embed'
            data = {'embeddings': [[0.2, 0.4]]}
        elif url.endswith('/settings/embedders'):
            kind = 'settings'
            data = {'ollama': dict(source='ollama', model=self.config.ai_embeddings_model,
                                   url=self.config.ai_embeddings_url)}
        elif url.endswith('/indexes/books'):
            kind = 'revision'
            data = dict(uid='books', primaryKey='id', createdAt='first', updatedAt='current')
        elif url.endswith('/search'):
            kind = 'hybrid' if 'hybrid' in payload else 'keyword'
            if kind == 'keyword' and 'vector' in payload:
                kind = 'vector'
            # The first hit belongs to a tag denied to this account.
            data = dict(hits=[{'id': i} for i in (8, 3, 4)][:payload.get('limit')])
            if kind == 'hybrid':
                data.update(semanticHitCount=0 if self.cold or self.fault in ('zero', 'model') else 2,
                            processingTimeMs=1500 if self.cold else 15)
        else:
            self.fail('Unexpected search request')
        self.events.append((kind, timeout))
        if kind == 'embed' and self.cold:
            raise engine.requests.ReadTimeout('Model is loading')
        if kind == 'embed' and self.fault == 'model':
            raise engine.requests.ConnectionError(ConnectionRefusedError(errno.ECONNREFUSED, 'Refused'))
        if kind != 'embed' and self.fault in ('refused', 'timeout', kind):
            if self.fault == 'refused':
                raise engine.requests.ConnectionError(ConnectionRefusedError(errno.ECONNREFUSED, 'Refused'))
            raise engine.requests.ReadTimeout('No response')
        response = Mock(status_code=200)
        response.json.return_value = data
        return response

    def assert_sql(self, ai=True):
        result = self.case.submit('海', ai=ai)
        self.assertFalse(result['active_ai'])
        self.assertTrue(result['warnings'])
        rows = self.render.call_args.kwargs['entries']
        self.assertCountEqual([row.Books.id for row in rows], range(1, 8))
        self.assertFalse(self.case.state()['items'])

    def assert_recovered(self):
        result = self.case.submit('海', ai=True)
        self.assertTrue(result['active_ai'])
        self.assertFalse(result['warnings'])
        self.assertEqual(result['count'], 2)
        self.assertIn('hybrid', [kind for kind, _ in self.events])
        self.assertEqual([item['mode'] for item in self.case.state()['items']], ['ai'])
        for service in ('meili', 'ai'):
            self.assertEqual(search_breaker.snapshot(self.config)[service]['state'], 'closed')

    def test_refusal_bypasses_suggestions_and_both_search_modes_until_probe(self):
        self.fault = 'refused'
        self.assert_sql()
        self.assertEqual([kind for kind, _ in self.events], ['revision'])
        self.assertEqual(search_breaker.snapshot(self.config)['meili']['state'], 'open')
        self.events.clear()
        self.fault = None
        self.clock.return_value += 14
        self.assert_sql()
        self.assert_sql(ai=False)
        with self.case.app.test_request_context('/ajax/suggest?q=海'):
            suggestions = search.suggest.__wrapped__().json['suggestions']
        self.assertCountEqual([item['id'] for item in suggestions], range(1, 8))
        self.assertEqual(self.events, [])
        self.clock.return_value += 1
        self.assert_recovered()
        self.assertEqual(self.events[0][0], 'keyword')

    def test_revision_and_probe_timeout_skip_the_expensive_hybrid_attempt(self):
        self.fault = 'timeout'
        self.assert_sql()
        self.assertEqual([kind for kind, _ in self.events], ['revision', 'keyword'])
        self.assertLessEqual(self.events[1][1], 0.8)
        self.assertEqual(search_breaker.snapshot(self.config)['meili']['state'], 'open')
        self.assertEqual(search_breaker.snapshot(self.config)['ai']['state'], 'closed')

    def test_revision_timeout_alone_does_not_disable_a_healthy_index(self):
        self.fault = 'revision'
        self.assert_recovered()
        self.assertEqual([kind for kind, _ in self.events[:2]], ['revision', 'keyword'])

    def test_cold_model_timeout_and_zero_semantic_hits_preserve_both_services(self):
        self.cold = True
        result = self.case.submit('海', ai=True)
        self.assertEqual(result['count'], 2)
        self.assertFalse(self.case.state()['items'])
        timeouts = dict(self.events)
        self.assertGreaterEqual(timeouts['embed'], 5)
        self.assertGreaterEqual(timeouts['hybrid'], 10)
        for service in ('meili', 'ai'):
            self.assertEqual(search_breaker.snapshot(self.config)[service]['state'], 'closed')
        self.events.clear()
        self.cold = False
        self.assert_recovered()

    def test_repeated_zero_semantic_hits_do_not_count_as_transport_failures(self):
        self.fault = 'zero'
        for query in ('blue', 'sky', 'sea'):
            self.assertEqual(self.case.submit(query, ai=True)['count'], 2)
        self.assertEqual([kind for kind, _ in self.events].count('hybrid'), 3)
        self.assertEqual(search_breaker.snapshot(self.config)['ai']['state'], 'closed')
        self.assertEqual(search_breaker.snapshot(self.config)['meili']['state'], 'closed')

    def test_repeat_cold_timeouts_do_not_disable_later_hybrid_requests(self):
        self.cold = True
        for query in ('blue', 'sky', 'sea'):
            result = self.case.submit(query, ai=True)
            self.assertTrue(result['active_ai'])
            self.assertTrue(result['warnings'])
        self.assertEqual([kind for kind, _ in self.events].count('embed'), 3)
        self.warm.assert_not_called()
        self.cold = False
        self.events.clear()
        self.assert_recovered()

    def test_cached_ids_do_not_mask_an_open_model_circuit(self):
        self.assert_recovered()
        self.case.client.delete('/ajax/search-history')
        model = search_breaker.ai(self.config)
        token = model.admit(None)
        model.fail(token)
        model.fail(token)
        self.events.clear()
        result = self.case.submit('海', ai=True)
        self.assertFalse(result['active_ai'])
        self.assertEqual([kind for kind, _ in self.events], ['revision', 'keyword'])
        self.assertFalse(self.case.state()['items'])

    def refuse_model_twice(self):
        self.fault = 'model'
        for state in ('closed', 'open'):
            result = self.case.submit('海', ai=True)
            self.assertEqual(result['count'], 2)
            self.assertTrue(result['warnings'])
            self.assertEqual(search_breaker.snapshot(self.config)['ai']['state'], state)
            self.assertEqual(search_breaker.snapshot(self.config)['meili']['state'], 'closed')
        self.assertFalse(self.case.state()['items'])
        self.warm.assert_called_once_with()
        self.events.clear()
        self.fault = None

    def test_only_model_opens_and_next_query_recovers_after_thirty_seconds(self):
        self.refuse_model_twice()
        self.clock.return_value += 29
        result = self.case.submit('海', ai=True)
        self.assertFalse(result['active_ai'])
        self.assertEqual(result['count'], 2)
        self.assertEqual([kind for kind, _ in self.events], ['revision', 'keyword'])
        self.assertFalse(self.case.state()['items'])
        self.clock.return_value += 1
        self.assert_recovered()

    def test_successful_background_warmup_restores_hybrid_before_expiry(self):
        self.refuse_model_twice()
        self.assertEqual(search_breaker.snapshot(self.config)['ai']['retry_after'], 30)
        self.assertTrue(search_warmup._probe(search_warmup._target()))
        self.assertEqual(search_breaker.snapshot(self.config)['ai']['state'], 'closed')
        self.assert_recovered()
