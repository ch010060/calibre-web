"""Exercise the actual suggestion route under the library's account restrictions."""
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import event, text

import test_library_query as fixture
from test_library_controls import SITE, library_page, serve_library, sync_playwright
from cps import ai_tags, creator_directory, creator_identity, db, search, search_suggestions, smart_filters, ub


class SearchSuggestionsTest(unittest.TestCase):
    def setUp(self):
        fixture.LibraryQueryTest.setUp(self)
        self.app.add_url_rule('/creators', endpoint='web.creator_directory')
        self.app.add_url_rule('/creators/<key>/portrait', endpoint='web.creator_portrait')
        self.app.add_url_rule('/book/<book_id>', endpoint='web.show_book')
        self.app.add_url_rule('/cover/<book_id>', endpoint='web.get_cover')
        with self.library.session.bind.begin() as con:
            con.execute(text('PRAGMA query_only=OFF'))
            ub.AITag.__table__.create(con)
            con.execute(db.Books.__table__.update().values(uuid=db.Books.id))
            con.execute(db.Tags.__table__.insert(), [
                dict(id=3, name='原作:海岸'), dict(id=4, name='地點:海岸'), dict(id=5, name='其他:畫集')])
            con.execute(db.books_tags_link.insert(), [
                dict(book=1, tag=3), dict(book=8, tag=4), dict(book=2, tag=5)])
            con.execute(ub.AITag.__table__.insert(), [
                dict(book_id=i, book_uuid=str(i) if i != 5 else 'old', tag_id=3, tag_name='原作:海岸', state=state)
                for i, state in [(1, 'accepted'), (2, 'pending'), (3, 'promoted'), (5, 'accepted'), (8, 'accepted')]])
            con.execute(text('PRAGMA query_only=ON'))
        self.data = dict(books={str(i): dict(uuid=str(i) if i != 5 else 'old') for i in range(1, 9)},
                         profiles={
                             'a1': dict(name='光', terms={'光', '海岸'}, kind='作者', image=True, books=[1, 3, 8]),
                             'c2': dict(name='光', terms={'光', '海岸'}, kind='社團', books=[1]),
                             'a3': dict(name='隱藏', terms={'海岸'}, kind='作者', books=[8]),
                             'a4': dict(name='已移除', terms={'海岸'}, kind='作者', books=[5]),
                         })
        for mock in (patch.object(search.meili, 'is_enabled', return_value=False),
                     patch.object(search, 'cover_version', return_value='v'),
                     patch.object(creator_identity, 'catalog', return_value=self.data),
                     patch.object(creator_directory, 'calibre_db', self.library),
                     patch.object(smart_filters, 'calibre_db', self.library),
                     patch.object(smart_filters, 'current_user', fixture.web.current_user),
                     patch.object(ai_tags, 'current_user', fixture.web.current_user)):
            mock.start()
            self.addCleanup(mock.stop)

    def suggest(self, term, groups=1):
        with self.app.test_request_context('/ajax/suggest', query_string=dict(q=term, groups=groups)):
            search.g.user = fixture.web.current_user
            response = search.suggest.__wrapped__()
            self.assertIn('no-store', response.headers['Cache-Control'])
            return response.get_json()

    def test_visibility_aliases_and_live_tag_links(self):
        data = self.suggest('海岸')
        self.assertFalse(data['unavailable'])
        groups = data['groups']
        self.assertEqual([(row['kind'], row['count'], row['href']) for row in groups['creators']],
                         [('作者', 2, '/creators?who=a1'), ('社團', 1, '/creators?who=c2')])
        self.assertEqual(groups['tags'], [dict(name='原作:海岸', count=2, query='標籤:原作:海岸')])
        self.assertEqual(self.suggest('社團：光')['groups']['creators'][0]['href'], '/creators?who=c2')
        self.assertEqual(self.suggest('標籤:Hidden')['groups']['tags'], [])
        self.assertEqual(self.suggest('畫冊')['groups']['tags'][0]['query'], '標籤:其他:畫集')
        self.assertEqual(self.suggest('系列：ＣＩＴＹ')['groups']['series'],
                         [dict(name='City 10', count=4, query='系列:City 10'),
                          dict(name='City 2', count=3, query='系列:City 2')])

    def test_bounded_queries_and_legacy_fallback(self):
        legacy = self.suggest('海', 0)
        self.assertEqual(set(legacy), {'suggestions'})
        self.assertEqual(len(legacy['suggestions']), 7)
        self.assertEqual(self.suggest('海')['suggestions'], legacy['suggestions'])
        statements = []
        event.listen(self.library.session.bind, 'before_cursor_execute', lambda *args: statements.append(args[2]))
        self.suggest('海')
        count = len(statements)
        self.data['profiles'].update({f'a{i}': self.data['profiles']['a1'] for i in range(10, 120)})
        self.assertEqual(len(self.suggest('海')['groups']['creators']), 3)
        self.assertEqual(len(statements), count * 2)
        with patch.object(search_suggestions, 'categories', side_effect=OSError), patch.object(search, 'log'):
            response = self.suggest('海')
            self.assertTrue(response['unavailable'])
            self.assertEqual(response['suggestions'], legacy['suggestions'])

    def test_related_tags_need_an_unambiguous_author(self):
        self.assertEqual(self.suggest('光')['groups']['tags'], [])
        self.data['profiles']['a1']['terms'].add('別名')
        self.assertEqual({row['name'] for row in self.suggest('別名')['groups']['tags']}, {'水_%', '原作:海岸'})


@unittest.skipUnless(sync_playwright, 'Browser probes need Playwright')
class SuggestionBrowserTest(unittest.TestCase):
    def test_ime_keyboard_and_typed_links(self):
        with sync_playwright() as pw:
            if not Path(pw.webkit.executable_path).exists():
                self.skipTest('Install Playwright WebKit for this regression')
            browser = pw.webkit.launch(headless=True)
            page = browser.new_page(viewport=dict(width=1440, height=900))
            page.set_default_timeout(5000)
            html = library_page()
            requests = []

            def suggest(route):
                requests.append(parse_qs(urlsplit(route.request.url).query))
                route.fulfill(json=dict(
                    groups=dict(creators=[dict(name='光', kind='作者', count=3, href='/creators?who=a1')],
                                tags=[dict(name='原作:海岸', count=1, query='標籤:原作:海岸')],
                                series=[dict(name='海岸' * 25, count=2, query='系列:海岸')]),
                    suggestions=[dict(href=f'/book/{i}', cover='/cover/1', title='海岸' * 20) for i in range(1, 9)]))

            page.route('**/*', lambda route: serve_library(route, html))
            page.route('**/ajax/suggest?*', suggest)
            page.goto(SITE)
            field = page.locator('#query')
            field.focus()
            field.dispatch_event('compositionstart')
            field.fill('海岸')
            page.wait_for_timeout(300)
            self.assertEqual(requests, [])
            field.dispatch_event('compositionend')
            page.locator('.sh-creator').wait_for()
            self.assertEqual(requests[0]['groups'], ['1'])
            self.assertEqual(page.locator('.sh-creator').get_attribute('href'), '/creators?who=a1')
            self.assertEqual(page.locator('.sh-titles a').count(), 8)
            for width in (1440, 834, 390):
                page.set_viewport_size(dict(width=width, height=844))
                page.wait_for_function("""() => {
                    const el = document.querySelector('.sh-categories');
                    return el && el.scrollWidth <= el.clientWidth + 1;
                }""")
            for _ in range(11):
                field.press('ArrowDown')
            self.assertEqual(page.locator('.sh-titles .active').get_attribute('href'), '/book/8')
            self.assertTrue(page.locator('.sh-titles').evaluate('el => el.scrollLeft > 0'))
            for _ in range(9):
                field.press('ArrowUp')
            with page.expect_request('**/search.simple_search') as result:
                field.press('Enter')
            fields = parse_qs(result.value.post_data)
            self.assertEqual(fields['query'], ['標籤:原作:海岸'])
            self.assertEqual(fields['ai'], ['0'])
            browser.close()
