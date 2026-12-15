"""In-memory tests for book-list progress and its shared SQLite predicate."""
import unittest
from collections import namedtuple
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import Column, Integer, create_engine, event
from sqlalchemy.orm import sessionmaker

from cps import calibre_db, db, ub
from cps.library_progress import comic_bookmark_filter, library_progress


class Pages(db.declarative_base()):
    __tablename__ = "custom_column_8"
    id = Column(Integer, primary_key=True)
    book = Column(Integer)
    value = Column(Integer)


Entry = namedtuple("Entry", "Books archived status")


class LibraryProgressTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (ub.Bookmark, db.CustomColumns, Pages):
            model.__table__.create(engine)
        session = sessionmaker(bind=engine)()
        self.addCleanup(session.close)
        self.session = session
        for replacement in (patch.object(ub, "session", session), patch.object(calibre_db, "session", session),
                            patch.dict(db.cc_classes, {8: Pages})):
            replacement.start()
            self.addCleanup(replacement.stop)
        session.add(db.CustomColumns(id=8, label="pages", datatype="int", mark_for_delete=False))
        session.commit()
        self.sql = []
        event.listen(engine, "before_cursor_execute", lambda *args: self.sql.append(args[2]))

    def bookmark(self, book, key, fmt="CBZ", owner=7):
        self.session.add(ub.Bookmark(book_id=book, user_id=owner, bookmark_key=key, format=fmt))

    def test_chinese_page_column_with_search_transliteration(self):
        self.session.query(db.CustomColumns).update({db.CustomColumns.label: "頁數"})
        self.session.connection().connection.create_function("lower", 1, db.lcase)
        self.bookmark(1, "4")
        self.session.add(Pages(book=1, value=20))
        progress = library_progress([Entry(SimpleNamespace(id=1), False, None)], 7)
        self.assertEqual(progress[1]["percent"], 25)

    def test_progress_batch_and_read_status_precedence(self):
        entries = [Entry(SimpleNamespace(id=i), False, None) for i in range(1, 61)]
        for item in entries:
            self.bookmark(item.Books.id, "10")
            self.session.add(Pages(book=item.Books.id, value=44))
        self.bookmark(1, "9", "CBR")
        self.bookmark(2, "20", "CBT", owner=8)
        entries[2] = entries[2]._replace(status=True)
        self.session.commit()
        self.sql.clear()
        progress = library_progress(entries, 7)
        self.assertEqual(len(self.sql), 3)
        self.assertEqual(len(progress), 59)
        self.assertEqual(progress[1], dict(page=10, total=44, percent=23))
        self.assertEqual(progress[2], dict(page=11, total=44, percent=25))
        self.assertNotIn(3, progress)

    def test_missing_or_stale_totals_do_not_claim_completion(self):
        for i in range(1, 5):
            self.bookmark(i, "19", "cbt")
        self.session.add_all([Pages(book=1, value=5), Pages(book=2, value=0), Pages(book=3, value=20)])
        entries = [Entry(SimpleNamespace(id=i), False, False) for i in range(1, 5)]
        entries.append(Entry(SimpleNamespace(id=5), False, ub.ReadBook.STATUS_IN_PROGRESS))
        progress = library_progress(entries, 7)
        for book_id in (1, 2, 4):
            self.assertEqual(progress[book_id], dict(page=20, total=None, percent=None))
        self.assertEqual(progress[3], dict(page=20, total=20, percent=99))
        self.assertEqual(progress[5], dict(page=None, total=None, percent=None))
        self.session.query(db.CustomColumns).update({"mark_for_delete": True})
        self.assertEqual(library_progress(entries, 7)[3], dict(page=20, total=None, percent=None))

    def test_filters_reject_non_comics_cover_and_non_numeric_positions(self):
        for i, key in enumerate(["0", "-4", "2.5", "20%", " ", None, "2a", "3" * 100, "５"]):
            self.bookmark(i, key)
        self.bookmark(90, "5", "PDF")
        self.bookmark(91, "5", "EPUB")
        self.bookmark(92, "5", owner=8)
        self.bookmark(93, "5")
        self.bookmark(None, "5")
        ids = self.session.query(ub.Bookmark.book_id)
        self.assertEqual(ids.filter(comic_bookmark_filter(7)).all(), [(93,)])
        self.assertEqual(ids.filter(comic_bookmark_filter(None)).all(), [])
        self.sql.clear()
        self.assertEqual(library_progress([Entry(SimpleNamespace(id=93), False, None)], None), {})
        self.assertEqual(library_progress([], 7), {})
        self.assertEqual(self.sql, [])
