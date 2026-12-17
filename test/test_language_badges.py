"""The same metadata-only flags in every library view, without lazy loads."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jinja2 import Environment
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

import cps
from cps import language_badges as badges
if __package__:
    from . import test_library_controls as fixture
else:
    import test_library_controls as fixture


class LanguageBadgeTest(unittest.TestCase):
    def test_priority_aliases_and_unknown_languages(self):
        book = SimpleNamespace(languages=[SimpleNamespace(lang_code=value) for value in ("JPN", " chi ")])
        self.assertEqual(badges.detail_language(book, SimpleNamespace()), "zh")
        for selected, expected in [([], None), (["ja"], "ja"), (["ja", "zh"], "zh")]:
            user = SimpleNamespace(view_settings={"language_badges": selected})
            self.assertEqual(badges.detail_language(book, user), expected)
        for code in (None, "", "eng", "unknown"):
            self.assertIsNone(badges.selected_language([code], ["zh", "ja"]))

    def test_one_query_for_grid_and_list_and_none_when_off(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as con:
            con.execute(text("CREATE TABLE languages(id INTEGER PRIMARY KEY, lang_code TEXT)"))
            con.execute(text("CREATE TABLE books_languages_link(book INTEGER, lang_code INTEGER)"))
            con.execute(text("INSERT INTO languages VALUES(1, 'zho'),(2, 'jpn'),(3, 'eng')"))
            con.execute(text("INSERT INTO books_languages_link VALUES (1,1),(2,2),(3,3),(5,1),(5,2),(61,1)"))
        queries = []
        event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
        session = sessionmaker(bind=engine)()
        self.addCleanup(session.close)
        with patch.object(cps, "calibre_db", SimpleNamespace(session=session)):
            user = SimpleNamespace(view_settings={"language_badges": []})
            self.assertEqual(badges.cover_languages(range(1, 61), user), {})
            self.assertFalse(queries)
            user.view_settings = {}
            with patch.object(fixture, "Environment", self.environment(user)):
                for section in ("newest", "author", "search", "advsearch", "shelf", "discover"):
                    with self.subTest(section=section):
                        queries.clear()
                        html = fixture.library_page(section=section, metadata=True, total=60,
                                                    books=[("Test", "A")] * 60)
                        self.assertEqual(len(queries), 1)
                        self.assertEqual(html.count('class="book-language-flag" data-language="zh"'),
                                         2 if section in ("shelf", "discover") else 4)
                        self.assertNotIn('class="book-language-flag" data-language="ja"', html)
                        self.assertIn("中國翻譯", html)

    @staticmethod
    def environment(user):
        def build(**kwargs):
            env = Environment(**kwargs)
            env.globals["cover_languages"] = lambda ids, _: badges.cover_languages(ids, user)
            return env
        return build
