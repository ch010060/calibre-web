"""Ordering and filtering shared by the paged library views."""

import re
from unicodedata import normalize

from flask import has_request_context, request
from flask_login import current_user
from sqlalchemy import Float, Integer, and_, case, cast, func, or_
from sqlalchemy.orm import selectinload

from . import db, ub
from .language_badges import LANGUAGE_ALIASES


_numbers = re.compile(r'[0-9]+')
LIST_FILTERS = ("quick", "read_state", "stars", "book_lang")


def _fold(value):
    return normalize("NFKC", value or "").casefold()


def _number_key(match):
    # Compare the lengths before the digits. No machine integer limit or
    # dependence on leading zeroes, even for very long numeric identifiers.
    digits = match.group().lstrip("0") or "0"
    return "0%010d%s" % (len(digits), digits)


def natural_key(value):
    return _numbers.sub(_number_key, _fold(value))


def register_functions(connection, _record):
    connection.create_function("cw_natural", 1, natural_key)
    connection.create_function("cw_fold", 1, _fold)


def search_page_query(query):
    if has_request_context() and request.endpoint == "web.books_list":
        return query.options(
            selectinload(db.Books.authors), selectinload(db.Books.publishers),
            selectinload(db.Books.series), selectinload(db.Books.ratings), selectinload(db.Books.data),
            selectinload(db.Books.tags),
        )
    return query


def load_search_relations(session, entries):
    # Search keeps all matching IDs for shelf actions. Batch-fill only the
    # visible ORM objects in this session's identity map.
    if entries and has_request_context() and request.endpoint == "web.books_list":
        search_page_query(session.query(db.Books).filter(db.Books.id.in_([row[0].id for row in entries]))).all()


def _read_order(session, read_column):
    from .library_progress import comic_bookmark_filter

    if read_column:
        custom = db.cc_classes.get(read_column)
        status = custom.value if custom is not None else 0
    else:
        status = ub.ReadBook.read_status
    user_id = current_user.id if current_user.is_authenticated else None
    bookmarked = session.query(ub.Bookmark.book_id).filter(comic_bookmark_filter(user_id))
    # The read status takes precedence over a saved position.
    return case({ub.ReadBook.STATUS_FINISHED: 2, ub.ReadBook.STATUS_IN_PROGRESS: 1},
                value=status, else_=cast(db.Books.id.in_(bookmarked), Integer))


def _related(session, link, field):
    # A scalar avoids an extra join multiplying rows before LIMIT/OFFSET.
    query = (session.query(func.min(field)).select_from(link).join(field.class_)
             .filter(link.c.book == db.Books.id).correlate(db.Books))
    return query.scalar_subquery() if hasattr(query, "scalar_subquery") else query.as_scalar()


def column_order(session, sort_param, read_column):
    if sort_param in ("abc", "zyx"):
        fields = [func.cw_natural(db.Books.title)]
    elif sort_param in ("authaz", "authza"):
        fields = [db.Books.author_sort]
    elif sort_param in ("seriesasc", "seriesdesc"):
        name = _related(session, db.books_series_link, db.Series.name)
        fields = [func.cw_natural(name), cast(db.Books.series_index, Float)]
    elif sort_param in ("circleasc", "circledesc"):
        fields = [func.cw_natural(_related(session, db.books_publishers_link, db.Publishers.name))]
    elif sort_param in ("ratingasc", "ratingdesc"):
        fields = [func.coalesce(_related(session, db.books_ratings_link, db.Ratings.rating), 0)]
    elif sort_param in ("readasc", "readdesc"):
        fields = [_read_order(session, read_column)]
    else:
        return None
    if sort_param not in ("abc", "zyx"):
        fields.append(func.cw_natural(db.Books.title))
    fields.append(db.Books.id)
    if sort_param in ("zyx", "authza") or sort_param.endswith("desc"):
        return [field.desc() for field in fields]
    return fields


def has_list_filters():
    # OPDS, management and background tasks also use the paged query helpers.
    return (has_request_context() and request.endpoint in ("web.index", "web.books_list")
            and any(request.args.get(key, "").strip() for key in LIST_FILTERS))


def apply_filters(query, read_column):
    if not has_list_filters():
        return query
    return apply_list_filters(query, read_column, request.args)


def apply_list_filters(query, read_column, values):
    """Apply the same intersection to request parameters or a persisted filter."""
    from .creator_identity import book_ids

    books = db.Books
    language = values.get("book_lang")
    if language:
        # Filter by metadata before COUNT / LIMIT. A multilingual book can
        # match either language, independently of the user's visible badge.
        code = func.lower(func.trim(db.Languages.lang_code))
        if language in LANGUAGE_ALIASES:
            query = query.filter(books.languages.any(code.in_(LANGUAGE_ALIASES[language])))
        elif language == "unset":
            query = query.filter(~books.languages.any(code != ""))
    # Bound the number of expressions for pasted text. Keep the remainder as
    # a single phrase. INSTR treats % and _ literally, unlike LIKE.
    quick = _fold(values.get("quick", "")).strip()
    parts = quick.split(None, 7)
    clauses = []
    for part in parts:
        def matches(column):
            return func.instr(func.cw_fold(column), part) > 0

        series = db.Series.name + " (" + func.printf("%g", books.series_index) + ")"
        raw = or_(
            matches(books.title),
            books.authors.any(matches(func.replace(db.Authors.name, "|", ","))),
            books.publishers.any(matches(db.Publishers.name)),
            books.series.any(matches(series)),
            books.tags.any(matches(db.Tags.name)),
        )
        # The enclosing list decides whether this is an archive or a regular shelf.
        aliases = book_ids(part, include_archived=True)
        clauses.append(or_(raw, books.id.in_(aliases)) if aliases else raw)
    if parts:
        # A complete alias can itself contain spaces, unlike a list of independent keywords.
        phrase = book_ids(quick, include_archived=True) if len(parts) > 1 else None
        query = query.filter(or_(and_(*clauses), books.id.in_(phrase)) if phrase else and_(*clauses))
    state = {"unread": 0, "reading": 1, "read": 2}.get(values.get("read_state"))
    if state is not None:
        query = query.filter(_read_order(query.session, read_column) == state)
    try:
        stars = int(values.get("stars", ""))
    except (TypeError, ValueError):
        stars = None
    if stars == 0:
        query = query.filter(~books.ratings.any(db.Ratings.rating > 0))
    elif stars is not None and 1 <= stars <= 5:
        query = query.filter(books.ratings.any(db.Ratings.rating.between(stars * 2, stars * 2 + 1)))
    return query
