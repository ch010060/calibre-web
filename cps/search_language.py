"""Project the language field into the existing search vocabulary only."""
from sqlalchemy import func, literal

from .language_badges import LANGUAGE_ALIASES


# Keep the original embedding input and reviewed aliases. Other languages
# had no search label, so adding them would change existing rankings.
CHINESE = "語言:漢語"
LEGACY = (CHINESE, "語言：漢語")
CHINESE_CODES = LANGUAGE_ALIASES["zh"]


def is_chinese(column):
    return func.lower(func.trim(column)).in_(CHINESE_CODES)


def search_tags(session, ids=None):
    """One relation shared by candidate recall and both rankers."""
    from . import db

    tags = db.books_tags_link.c
    languages = db.books_languages_link.c
    actual = (session.query(tags.book.label("book"), db.Tags.name.label("name"))
              .select_from(db.books_tags_link).join(db.Tags, db.Tags.id == tags.tag)
              .filter(~db.Tags.name.in_(LEGACY)))
    derived = (session.query(languages.book.label("book"), literal(CHINESE).label("name"))
               .select_from(db.books_languages_link).join(db.Languages, db.Languages.id == languages.lang_code)
               .filter(is_chinese(db.Languages.lang_code)).distinct())
    if ids is not None:
        actual = actual.filter(tags.book.in_(ids))
        derived = derived.filter(languages.book.in_(ids))
    return actual.union_all(derived).subquery().c


def project_documents(connection, schema, documents):
    """Match the SQLite NOCASE ordering used for Meilisearch's doc.tags."""
    placeholders = ",".join("?" for _ in CHINESE_CODES)
    chinese = {row[0] for row in connection.execute(
        f"SELECT link.book FROM {schema}.books_languages_link link "
        f"JOIN {schema}.languages lang ON lang.id = link.lang_code "
        f"WHERE lower(trim(lang.lang_code)) IN ({placeholders})", CHINESE_CODES)}
    for key, doc in documents.items():
        tags = [name for name in doc["tags"] if name not in LEGACY]
        if key in chinese:
            # SQLite NOCASE folds ASCII only. This label has no ASCII letters,
            # so the first differing character gives the same insertion point.
            index = next((i for i, name in enumerate(tags) if name > CHINESE), len(tags))
            tags.insert(index, CHINESE)
        doc["tags"] = tags
