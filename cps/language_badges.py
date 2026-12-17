"""Language markers for visible book covers. Never infer a language from a series."""
from collections import defaultdict


LANGUAGE_ALIASES = {
    "zh": ("zho", "chi", "zh", "zh-tw", "zh-cn", "zh-hant", "zh-hans"),
    "ja": ("jpn", "ja", "ja-jp"),
}


def language_codes(values):
    """Return supported languages in deterministic display priority."""
    codes = {(value or "").strip().lower() for value in values}
    return [key for key, aliases in LANGUAGE_ALIASES.items() if not codes.isdisjoint(aliases)]


def enabled_languages(user):
    settings = getattr(user, "view_settings", None)
    selected = settings.get("language_badges") if isinstance(settings, dict) else None
    if not isinstance(selected, list):
        return ["zh"]
    return [key for key in LANGUAGE_ALIASES if key in selected]


def selected_language(values, enabled):
    return next((code for code in language_codes(values) if code in enabled), None)


def _language_rows(ids):
    from . import calibre_db, db

    links = db.books_languages_link.c
    return (calibre_db.session.query(links.book, db.Languages.lang_code)
            .select_from(db.books_languages_link)
            .join(db.Languages, db.Languages.id == links.lang_code)
            .filter(links.book.in_(ids)).all())


def cover_languages(ids, user):
    """Batch only the current page of already authorized book IDs."""
    enabled = enabled_languages(user)
    if not enabled:
        return {}
    ids = list(dict.fromkeys(ids))
    by_book = defaultdict(list)
    for start in range(0, len(ids), 900):
        for book_id, value in _language_rows(ids[start:start + 900]):
            by_book[book_id].append(value)
    return {book_id: selected_language(values, enabled) for book_id, values in by_book.items()}


def detail_language(book, user):
    return selected_language((language.lang_code for language in book.languages), enabled_languages(user))
