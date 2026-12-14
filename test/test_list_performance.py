"""Read-only list queries and isolated browser interaction regressions."""
import unittest
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest.mock import patch

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import cps

with NamedTemporaryFile() as mapping, patch.object(cps.cli_param, "gd_path", mapping.name, create=True):
    from cps import db, web

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class ListQueryTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as con:
            con.exec_driver_sql("ATTACH ':memory:' AS calibre")
            db.Base.metadata.create_all(con)
            con.execute(db.Books.__table__.insert(), [
                dict(id=i, title=str(i), author_sort="A") for i in range(1, 7)
            ])
            con.execute(db.Authors.__table__.insert(), [
                dict(id=1, name="A|B", sort="B, A"), dict(id=2, name="Hidden", sort="H")
            ])
            con.execute(db.books_authors_link.insert(), [
                dict(book=1, author=1), dict(book=2, author=1), dict(book=5, author=2)
            ])
            con.execute(db.Tags.__table__.insert(), [
                dict(id=1, name="é"), dict(id=2, name="É"), dict(id=3, name="Alpha"), dict(id=4, name="Hidden")
            ])
            con.execute(db.books_tags_link.insert(), [
                dict(book=1, tag=1), dict(book=2, tag=1), dict(book=2, tag=2),
                dict(book=3, tag=3), dict(book=5, tag=4)
            ])
            con.exec_driver_sql("PRAGMA query_only = ON")
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        self.calls = []
        event.listen(engine, "before_cursor_execute", lambda *args: self.calls.append(1))
        self.library = SimpleNamespace(session=self.session, common_filters=lambda: db.Books.id <= 4)
        self.user = SimpleNamespace(check_visibility=lambda flag: True, get_view_property=lambda *args: "asc")
        for name, value in (("current_user", self.user), ("calibre_db", self.library),
                            ("_", lambda label: label), ("render_title_template", lambda template, **args: args)):
            mock = patch.object(web, name, value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_author_names_are_formatted_without_loading_or_mutating_models(self):
        loaded = []
        event.listen(self.session, "loaded_as_persistent", lambda session, obj: loaded.append(type(obj)))
        view = web.author_list.__wrapped__()
        self.assertEqual([(a.name, a.sort, n) for a, n in view["entries"]], [("A,B", "B, A", 2)])
        self.assertEqual([c[0] for c in view["charlist"]], ["B"])
        self.assertNotIn(db.Authors, loaded)
        self.assertFalse(self.session.dirty)
        self.assertEqual(self.session.query(db.Authors.name).filter_by(id=1).scalar(), "A|B")

    def test_categories_count_untagged_and_filter_in_the_same_query(self):
        def rows():
            return [(tag.id, tag.name, n) for tag, n in web.category_list.__wrapped__()["entries"]]

        expected = [(3, "Alpha", 1), ("-1", "None", 1), (2, "É", 1), (1, "é", 2)]
        self.assertEqual(rows(), expected)
        self.assertEqual(len(self.calls), 1)
        self.user.get_view_property = lambda *args: "desc"
        self.assertEqual(rows(), expected[::-1])
        self.library.common_filters = lambda: db.Books.id <= 3
        self.assertEqual(rows(), [expected[3], expected[2], expected[0]])
        self.library.common_filters = lambda: db.Books.id < 0
        self.assertEqual(rows(), [])

    def test_untagged_sorts_after_a_matching_localized_tag_in_both_directions(self):
        with patch.object(web, "_", lambda value: "alpha" if value == "None" else value):
            for direction in ("asc", "desc"):
                self.user.get_view_property = lambda *args: direction
                entries = web.category_list.__wrapped__()["entries"]
                self.assertEqual([t.id for t, n in entries if t.name.lower() == "alpha"], [3, "-1"])

    def test_tag_filters_exclude_untagged_and_keep_other_tags_on_matching_books(self):
        self.library.common_filters = lambda: db.Books.tags.any(db.Tags.name == "É")
        view = web.category_list.__wrapped__()
        self.assertEqual([(t.id, n) for t, n in view["entries"]], [(2, 1), (1, 1)])


@unittest.skipUnless(sync_playwright, "Browser checks require Playwright")
class ListInteractionTest(unittest.TestCase):
    def test_filter_order_and_author_toggle_keep_columns_and_literal_text(self):
        root = Path(__file__).resolve().parents[1] / "cps"
        env = Environment(autoescape=True, loader=ChoiceLoader([
            DictLoader({"layout.html": "{% block body %}{% endblock %}"}),
            FileSystemLoader(str(root / "templates")),
        ]))
        entries = [(SimpleNamespace(id=i, name="Name <i>%s</i>" % i,
                                    sort=("A" if i <= 21 else "B") + str(i)), 1) for i in range(1, 25)]
        html = env.get_template("list.html").render(
            page="authorlist", title="Authors", data="author", entries=entries, charlist=["A", "B"], order=1,
            url_for=lambda endpoint, **kw: "/author/%s" % kw["book_id"], csrf_token=lambda: "", _=str)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page()
            page.set_default_timeout(3000)
            page.set_content(html)
            page.add_style_tag(path=str(root / "static/css/libs/bootstrap.min.css"))
            page.add_script_tag(path=str(root / "static/js/libs/jquery.min.js"))
            page.evaluate("""() => {
                window.getPath = () => "";
                window.saved = [];
                $.ajax = o => saved.push(JSON.parse(o.data));
            }""")
            page.add_script_tag(path=str(root / "static/js/filter_list.js"))

            def check(first, second):
                for name, ids in (("list", first), ("second", second)):
                    links = page.locator("#%s .row:visible a" % name)
                    self.assertEqual(links.evaluate_all("links => links.map(l => l.getAttribute('href'))"),
                                     ["/author/%s" % i for i in ids])

            page.locator(".char").first.click()
            check(range(1, 12), range(12, 22))
            page.locator("#desc").click()
            check(range(21, 10, -1), range(10, 0, -1))
            page.locator("#sort_name").click()
            self.assertEqual(page.locator("#list a:visible").first.inner_text(), "A21")
            page.locator("#sort_name").click()
            self.assertEqual(page.locator("#list a:visible").first.inner_text(), "Name <i>21</i>")
            page.locator(".char").last.click()
            check([24, 23, 22], [])
            page.locator("#asc").click()
            page.locator("#all").click()
            check(range(1, 13), range(13, 25))
            self.assertEqual(page.evaluate("saved"), [{"author": {"dir": "desc"}}, {"author": {"dir": "asc"}}])
            browser.close()
