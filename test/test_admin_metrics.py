"""Admin dashboard figures use only an in-memory catalogue."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from cps import admin_metrics as metrics, db


class AdminMetricsTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as con:
            con.exec_driver_sql("ATTACH ':memory:' AS calibre")
            db.Base.metadata.create_all(con)
            con.execute(db.Books.__table__.insert(), [
                dict(id=i, title=str(i), author_sort="A") for i in range(1, 9)
            ])
            for model, link, key in [(db.Authors, db.books_authors_link, "author"),
                                     (db.Publishers, db.books_publishers_link, "publisher")]:
                con.execute(model.__table__.insert(), [dict(id=1, name="A"), dict(id=2, name="Restricted")])
                con.execute(link.insert(), [{"book": i, key: (1 if i < 8 else 2)} for i in range(1, 9)])
            con.execute(db.Tags.__table__.insert(), [
                dict(id=1, name="分類：B"), dict(id=2, name="分類: A"), dict(id=3, name="Restricted"),
                dict(id=4, name="分類:   ")
            ] + [dict(id=i, name="T%02d" % i) for i in range(5, 17)])
            con.execute(db.books_tags_link.insert(), [
                dict(book=1, tag=1), dict(book=1, tag=2), dict(book=2, tag=1), dict(book=8, tag=3),
                dict(book=3, tag=4)
            ] + [dict(book=4, tag=i) for i in range(5, 17)])
            con.execute(db.Series.__table__.insert(), [dict(id=i, name="S%d" % i) for i in range(1, 9)])
            con.execute(db.books_series_link.insert(), [dict(book=i, series=i) for i in range(1, 9)])
            con.exec_driver_sql("PRAGMA query_only = ON")
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        self.calls = []
        event.listen(engine, "before_cursor_execute", lambda *args: self.calls.append(args[2]))
        self.library = SimpleNamespace(session=self.session, common_filters=lambda **kw:
                                       ~db.Books.tags.any(db.Tags.name == "Restricted"))
        for name, value in (("calibre_db", self.library), ("current_user", SimpleNamespace(locale="zh_TW"))):
            stub = patch.object(metrics, name, value)
            stub.start()
            self.addCleanup(stub.stop)

    def test_overlapping_tags_and_exclusive_categories(self):
        data = metrics.library_metrics()
        self.assertEqual(data["books"], 7)
        self.assertEqual((data["authors"], data["publishers"], data["tags"]), (1, 1, 15))
        self.assertEqual(len(data["top_tags"]), 10)
        self.assertEqual(data["top_tags"][:2], [("分類：B", 2), ("T05", 1)])
        self.assertEqual(data["group_by"], "category")
        self.assertEqual(data["categories"], [("未分類", 5), ("A", 1), ("B", 1)])
        self.assertLessEqual(len(self.calls), 6)

    def test_series_fallback_can_group_overflow(self):
        self.library.common_filters = lambda **kw: db.Books.id >= 3
        data = metrics.library_metrics()
        self.assertEqual(data["group_by"], "series")
        self.assertEqual(data["categories"], [("S3", 1), ("S4", 1), ("S5", 1), ("S6", 1), ("其他", 2)])
        self.assertEqual(data["books"], 6)
        self.assertLessEqual(len(self.calls), 6)

    def test_empty_and_unavailable_are_distinct(self):
        self.library.common_filters = lambda **kw: db.Books.id < 0
        data = metrics.library_metrics()
        self.assertEqual(data["books"], 0)
        self.assertEqual(data["categories"], [])
        self.assertEqual(data["top_tags"], [])
        self.library.session = None
        self.assertIsNone(metrics.library_metrics())

    def test_query_failure_does_not_expose_private_data(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        self.library.session = sessionmaker(bind=engine)()
        self.addCleanup(self.library.session.close)
        with patch.object(metrics.logger, "create") as log:
            self.assertIsNone(metrics.library_metrics())
            self.assertNotIn("Restricted", str(log.return_value.warning.call_args))
