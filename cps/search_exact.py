"""Resolve catalog terms without putting private results in the shared engine cache."""
import re
from collections import defaultdict
from typing import NamedTuple

from flask import g
from sqlalchemy import Float, func, or_, text

from . import creator_identity, db, search_aliases, smart_filters
from .language_badges import LANGUAGE_ALIASES


_LANG = {"中文": "zh", "中文書": "zh", "漢語": "zh", "日文": "ja", "日語": "ja", "日文書": "ja"}
_TYPES = {"同人誌", "畫集", "單行本", "全彩"}


class Matches(NamedTuple):
    strict: bool = False
    ids: tuple = ()
    creator: bool = False

    def prioritize(self, ranked):
        """Keep relevance order within an author and among all remaining hits."""
        first = set(self.ids)
        return list(dict.fromkeys([i for i in ranked if i in first] + list(self.ids) + ranked))


def title_phrase(term):
    from .search import _TITLE_QUERY, _QUOTED_TEXT
    title = _TITLE_QUERY.match(search_aliases.normalize(term))
    phrase = title.group(1) if title else search_aliases.normalize(term)
    if _QUOTED_TEXT.fullmatch(phrase):
        return phrase[1:-1].strip()
    return phrase if title and not _QUOTED_TEXT.search(phrase) else None


def label_key(value):
    return re.sub(r"\s*:\s*", ":", search_aliases.normalize(value))


def literal_tail(term, query, seen):
    """Recover literal metadata hits beyond the engine window, without promoting them."""
    token = term.strip()
    if not token or len(token) > 256 or any(c in token for c in '"「」') or token.startswith("-"):
        return []
    books = db.Books
    matches = query.filter(or_(
        books.title.contains(token, autoescape=True),
        books.tags.any(db.Tags.name.contains(token, autoescape=True)),
        books.authors.any(db.Authors.name.contains(token, autoescape=True)),
        books.series.any(db.Series.name.contains(token, autoescape=True)),
        books.publishers.any(db.Publishers.name.contains(token, autoescape=True)),
        books.comments.any(db.Comments.text.contains(token, autoescape=True)),
    ))
    return [key for key, in matches.order_by(books.id.desc()) if key not in seen]


def _vocabulary(session):
    # Only static Calibre names, never AI assignments or account-specific book IDs.
    conn = session.connection()
    stamp = (conn.execute(text("PRAGMA calibre.data_version")).scalar(), conn.connection.total_changes)
    saved = conn.info.get("search_vocabulary")
    if not conn.connection.in_transaction and saved and saved[0] == stamp:
        return saved[1:]
    tags, series, full_tags = defaultdict(list), defaultdict(list), defaultdict(list)
    for key, name in session.query(db.Tags.id, db.Tags.name):
        full = label_key(name)
        full_tags[full].append(key)
        tags[full].append(key)
        leaf = search_aliases.ranking_label(full)
        if leaf and leaf != full:
            tags[leaf].append(key)
    for key, name in session.query(db.Series.id, db.Series.name):
        series[label_key(name)].append(key)
    if not conn.connection.in_transaction:
        conn.info["search_vocabulary"] = stamp, tags, series, full_tags
    return tags, series, full_tags


def _tag_ids(query, keys, include_ai):
    # The advanced search relation validates book UUID, tag identity and manual overrides.
    if not keys:
        return ()
    links = smart_filters.tag_links(include_ai and bool(g.get("user"))).c
    source = func.count(links.manual_book) if "manual_book" in links else func.count()
    matches = (query.join(links.book.table, links.book == db.Books.id)
               .filter(links.tag.in_(keys)).group_by(db.Books.id)
               .order_by(source.desc(), db.Books.id.desc()))
    return tuple(i for i, in matches)


def _explicit_keys(session, model, keys, raw):
    if len(keys) < 2:
        return keys
    # Calibre permits names that collapse under NFKC. A suggestion carries the original spelling.
    rows = session.query(model.id).filter(model.id.in_(keys), model.name.collate("BINARY") == raw.strip())
    return [key for key, in rows]


def resolve(term, visible, include_ai=True):
    """Require a complete expression. A word inside a description is not a filter."""
    value = label_key(term)
    if not value or len(value) > 256:
        return Matches()
    if value.startswith("語言:") and value[3:].strip() in _LANG:
        value = value[3:].strip()
    language = _LANG.get(value)
    label = search_aliases.canonical_label(value)
    if not language:
        for word, code in _LANG.items():
            if value.startswith(word) and search_aliases.canonical_label(value[len(word):].strip()) in _TYPES:
                language, label = code, search_aliases.canonical_label(value[len(word):].strip())
                break
    if language:
        query = visible().filter(db.Books.languages.any(
            func.lower(func.trim(db.Languages.lang_code)).in_(LANGUAGE_ALIASES[language])))
        if label not in _TYPES:
            return Matches(True, tuple(i for i, in query.order_by(db.Books.id.desc())))
    else:
        query = visible()

    if value.startswith(("作者:", "社團:")):
        kind, name = value.split(":", 1)
        creators = creator_identity.book_ids(name, kind, include_archived=True)
        rows = query.filter(db.Books.id.in_(creators)).order_by(db.Books.id.desc())
        return Matches(True, tuple(i for i, in rows))
    tags, series, full_tags = _vocabulary(query.session)
    if label in _TYPES and (label in tags or language):
        return Matches(True, _tag_ids(query, tags.get(label, []), include_ai))
    if value.startswith("標籤:"):
        keys = full_tags.get(value[3:].strip(), [])
        raw = re.split("[:：]", term, maxsplit=1)[-1]
        return Matches(True, _tag_ids(query, _explicit_keys(query.session, db.Tags, keys, raw), include_ai))
    explicit_series = value.startswith("系列:")
    if not explicit_series and ":" in value and (value in full_tags or value.startswith("原作:")):
        keys = _explicit_keys(query.session, db.Tags, full_tags.get(value, []), term)
        return Matches(True, _tag_ids(query, keys, include_ai))

    creators = () if explicit_series else creator_identity.unique_book_ids(term)
    if creators:
        rows = query.filter(db.Books.id.in_(creators)).order_by(db.Books.id.desc())
        return Matches(False, tuple(i for i, in rows), creator=True)
    # Unqualified names can also be book titles. Keep the other results available.
    if explicit_series or value in series:
        keys = series.get(value[3:].strip() if explicit_series else value, [])
        if explicit_series:
            keys = _explicit_keys(query.session, db.Series, keys, re.split("[:：]", term, maxsplit=1)[-1])
        rows = query.filter(db.Books.series.any(db.Series.id.in_(keys)))
        ordered = rows.order_by(db.Books.series_index.cast(Float), db.Books.id)
        return Matches(explicit_series, tuple(i for i, in ordered))
    if label and "原作:" + label in full_tags:
        keys = full_tags.get(label, []) + full_tags["原作:" + label]
        return Matches(False, _tag_ids(query, keys, include_ai))
    if len(tags.get(label, ())) == 1:
        return Matches(False, _tag_ids(query, tags[label], include_ai))
    return Matches()
