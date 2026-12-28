"""Author ordering uses only the current book's linked authors."""
from types import SimpleNamespace
from unittest import TestCase

from test_library_query import db


def book(sort, *keys):
    authors = [SimpleNamespace(id=i, sort=key) for i, key in enumerate(keys)]
    return SimpleNamespace(author_sort=sort, authors=authors)


class AuthorOrderTest(TestCase):
    def setUp(self):
        self.library = db.CalibreDB()

    def test_legacy_separator_on_combined_search_rows(self):
        item = book("South and North", "North", "South")
        rows = [SimpleNamespace(Books=item)]
        self.assertIs(self.library.order_authors(rows, True, True), rows)
        self.assertEqual([a.id for a in item.authors], [1, 0])

    def test_literal_group_name_takes_precedence(self):
        item = book("Rock and Roll & Jazz", "Jazz", "Rock and Roll", "Rock", "Roll")
        result = self.library.order_authors([item])
        self.assertEqual([a.id for a in result], [1, 0, 2, 3])

    def test_combined_single_author_keeps_loaded_collection(self):
        item = book("A", "A")
        original = item.authors
        self.library.order_authors([SimpleNamespace(Books=item)], True, True)
        self.assertIs(item.authors, original)

    def test_stale_or_missing_sort_preserves_unmatched_links(self):
        items = [book("Unknown & B & B", "A", "B", "B", None),
                 book(None, "C", "A"), book("B and Unknown", "A", "B"), book(None)]
        self.assertIs(self.library.order_authors(items, True), items)
        self.assertEqual([[a.id for a in item.ordered_authors] for item in items],
                         [[1, 2, 0, 3], [0, 1], [0, 1], []])
        self.assertEqual([a.id for a in items[0].authors], [0, 1, 2, 3])
