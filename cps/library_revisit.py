"""Revalidate the first newest grid without caching account data on the server."""
from hashlib import blake2s
from time import perf_counter

from flask import g, make_response, render_template, request
from flask_babel import get_locale
from flask_login import current_user

from . import config
from .jinjia import book_last_modified
from .language_badges import cover_languages
from .library_progress import library_progress


def _row(entry):
    # Keep in sync with library_books.html. External cover replacement does
    # not necessarily update the Calibre database or book.last_modified.
    book = entry.Books
    return (book.id, book.title, book_last_modified(book), entry[2],
            [(a.id, a.name) for a in book.authors],
            [(p.id, p.name) for p in book.publishers],
            [(s.id, s.name) for s in book.series], book.series_index,
            [r.rating for r in book.ratings], [d.format for d in book.data],
            [tag.name for tag in book.__dict__.get("tags", ())])


def render_latest(entries, pagination, title):
    start = perf_counter()
    user = current_user
    progress = library_progress(entries, user.id)
    progress_ms = (perf_counter() - start) * 1000
    badges = cover_languages([entry.Books.id for entry in entries], user)
    scope = (user.id, user.role, user.locale, str(get_locale()), request.script_root,
             config.config_calibre_uuid, user.filter_language(), user.list_allowed_tags(),
             user.list_denied_tags(), config.config_restricted_column, user.allowed_column_value,
             user.denied_column_value, title, progress, badges, [_row(entry) for entry in entries])
    revision = blake2s(repr(scope).encode(), digest_size=16).hexdigest()
    reuse = request.headers.get("X-Library-Rows") == revision
    checked = perf_counter()
    response = make_response(render_template(
        "library_revisit.html", title=title, instance=config.config_calibre_web_title,
        page="newest", order="new", entries=entries, pagination=pagination,
        personal_nav=True, cover_enabled=True, library_progress=progress, reuse_rows=reuse, row_badges=badges,
        nav_tw=g.user.locale in ("zh_Hant_TW", "zh_TW", "zh-Hant-TW")))
    response.headers["X-Library-Rows"] = revision
    response.headers["Cache-Control"] = "private, no-store"
    # Keep the original rows interval intact. Progress is a subinterval.
    response.headers["Server-Timing"] = "rows;dur=%.2f, render;dur=%.2f, progress;dur=%.2f" % (
        (checked - start) * 1000, (perf_counter() - checked) * 1000, progress_ms)
    return response
