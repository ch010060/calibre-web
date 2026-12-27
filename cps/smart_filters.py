"""Shared, typed search criteria. Persist values only, never SQL or a result set."""

import math
from datetime import datetime, timedelta

from flask_login import current_user
from sqlalchemy import false, func, null, or_

from . import calibre_db, config, db, isoLanguages, ub
from .library_query import LIST_FILTERS, apply_list_filters


_FIELDS = {"tag": "標籤", "serie": "類型", "shelf": "書架", "language": "語言", "extension": "格式"}
MULTI = tuple(prefix + field for field in _FIELDS for prefix in ("include_", "exclude_"))
_TEXT = {"book_title": "書名", "author_name": "作者", "publisher": "社團／出版社", "comment": "簡介",
         "publishstart": "出版晚於", "publishend": "出版早於", "ratinghigh": "評分 ≥", "ratinglow": "評分 ≤"}
_FLAGS = {"favorite": "我的收藏", "later": "想讀", "pages_saved": "有收藏頁面", "multi_author": "多位作者"}
_BOUNDS = {"min_pages": "至少 {} 頁", "max_pages": "最多 {} 頁", "added_days": "近 {} 天入庫",
           "later_days": "加入想讀已滿 {} 天"}
_READ = {"read": "已讀", "unread": "未讀", "reading": "閱讀中"}
_LANGUAGES = {"zh": "中文", "ja": "日文", "unset": "未設定"}
_SOURCES = {"author": ("作者", db.Authors, db.books_authors_link, db.Books.authors),
            "publisher": ("出版社", db.Publishers, db.books_publishers_link, db.Books.publishers),
            "category": ("分類", db.Tags, db.books_tags_link, db.Books.tags),
            "series": ("類型", db.Series, db.books_series_link, db.Books.series)}
_BUILTINS = {"personal-later": "想讀", "personal-favorite": "我的收藏", "read": "已讀", "unread": "未讀"}


def _positive(value, maximum=2**63 - 1):
    if type(value) not in (str, int) or not str(value).isdecimal() or not 0 < int(value) <= maximum:
        raise ValueError("數字超出範圍")
    return int(value)


def _text(value):
    if not isinstance(value, str) or len(value) > 2048 or "\x00" in value:
        raise ValueError("文字條件無效")
    return value.strip()


def _page_column():
    row = (calibre_db.session.query(db.CustomColumns.id)
           .filter(db.CustomColumns.datatype == "int", db.CustomColumns.mark_for_delete == false(),
                   db.CustomColumns.label.collate("NOCASE").in_(("pages", "頁數")))
           .order_by(db.CustomColumns.id).first())
    if not row or row.id not in db.cc_classes:
        raise ValueError("書庫未設定頁數欄位")
    return db.cc_classes[row.id]


def _columns():
    fields = {}
    for column in calibre_db.get_cc_columns(config, filter_config_custom_read=True):
        key = "custom_column_" + str(column.id)
        if column.mark_for_delete or column.id not in db.cc_classes or not hasattr(db.Books, key):
            continue
        if column.datatype == "datetime":
            fields[key + "_start"] = ("datetime", column.name + " ≥")
            fields[key + "_end"] = ("datetime", column.name + " ≤")
        else:
            fields[key] = (column.datatype, column.name)
    return fields


def has_page_counts():
    try:
        _page_column()
    except ValueError:
        return False
    return True


def _advanced(raw, labels):
    if not isinstance(raw, dict):
        raise ValueError("進階搜尋格式無效")
    result = {}
    columns = None
    for key, value in raw.items():
        if key == "ai_tags":
            if value not in ("0", "1"):
                raise ValueError("標籤來源無效")
            continue
        if key in ("csrf_token", "shelf_uuids") or value == "":
            continue
        if key in MULTI:
            if not isinstance(value, list):
                raise ValueError("多選條件無效")
            values = ([_text(v).upper() for v in value] if key.endswith("_extension")
                      else [str(_positive(v)) for v in value])
            if values:
                result[key] = list(dict.fromkeys(values))
            continue
        if key in _TEXT or key == "read_status":
            kind = {"read_status": "bool", "publishstart": "datetime", "publishend": "datetime",
                    "ratinghigh": "rating", "ratinglow": "rating"}.get(key)
        else:
            if columns is None:
                columns = _columns()
            if key not in columns:
                raise ValueError("進階搜尋欄位已失效")
            kind, labels[key] = columns[key]
        value = _text(value)
        if not value:
            continue
        if kind == "bool" and value not in ("True", "False"):
            raise ValueError("狀態無效")
        if kind == "int":
            value = str(int(value))
        if kind == "float" and not math.isfinite(float(value)):
            raise ValueError("數值無效")
        if kind == "datetime":
            value = datetime.strptime(value, "%Y-%m-%d").date().isoformat()
        if kind == "rating" and float(value) * 2 not in range(11):
            raise ValueError("評分無效")
        result[key] = value
    for low, high in (("publishstart", "publishend"), ("ratinghigh", "ratinglow")):
        if low in result and high in result:
            cast = float if low == "ratinghigh" else str
            if cast(result[low]) > cast(result[high]):
                raise ValueError("條件上下限顛倒")
    # A source toggle alone is not a search. Missing keys preserve older manual-only presets.
    if "ai_tags" in raw and ("include_tag" in result or "exclude_tag" in result):
        result["ai_tags"] = raw["ai_tags"]
    if "shelf_uuids" in raw:
        if not isinstance(raw["shelf_uuids"], dict):
            raise ValueError("書架識別碼無效")
        result["shelf_uuids"] = raw["shelf_uuids"]
    return result


def tag_links(include_ai):
    """Advanced facets only. Keep book access checks on the original calibre relations."""
    link = db.books_tags_link
    if not include_ai or current_user.is_anonymous or not current_user.is_authenticated:
        return link
    from .ai_tags import accepted_links

    session = calibre_db.session
    ai = accepted_links().alias("accepted_tags")
    manual = session.query(link.c.book.label("book"), link.c.tag.label("tag"), link.c.book.label("manual_book"))
    # Consumers count distinct books/tags or use sets, including when a book has both sources.
    return manual.union_all(session.query(ai.c.book, ai.c.tag, null())).subquery()


def _references(term, source, labels, include_archived):
    """Resolve only selected IDs. Never disclose a hidden book, tag or private shelf."""
    selected = {}
    session = calibre_db.session
    visible = None
    old_uuids = term.pop("shelf_uuids", {})
    for field in _FIELDS:
        keys = ("include_" + field, "exclude_" + field)
        ids = {item for key in keys for item in term.get(key, [])}
        if not ids:
            continue
        if field == "shelf":
            rows = (session.query(ub.Shelf.id, ub.Shelf.name, ub.Shelf.uuid)
                    .filter(ub.Shelf.id.in_(ids), or_(ub.Shelf.user_id == int(current_user.id),
                                                    ub.Shelf.is_public == 1)).all())
            names = {str(row.id): row.name for row in rows}
            term["shelf_uuids"] = {str(row.id): row.uuid for row in rows}
            if any(key in old_uuids and old_uuids[key] != uuid for key, uuid in term["shelf_uuids"].items()):
                raise ValueError("原書架已失效")
        else:
            if visible is None:
                visible = calibre_db.common_filters(True) if include_archived else calibre_db.common_filters()
            if field == "extension":
                rows = session.query(db.Data.format).join(db.Books).filter(db.Data.format.in_(ids), visible)
                names = {fmt.upper(): fmt for fmt, in rows.distinct()}
            else:
                model, link = {"tag": (db.Tags, db.books_tags_link), "serie": (db.Series, db.books_series_link),
                               "language": (db.Languages, db.books_languages_link)}[field]
                name = model.lang_code if field == "language" else model.name
                rows = session.query(model.id, name).join(link).join(db.Books).filter(model.id.in_(ids), visible)
                names = {str(code): label for code, label in rows.distinct()}
                if field == "tag" and "ai_tags" in term and ids != names.keys():
                    # An AI-only facet may remain selected when switching back to manual mode.
                    # Validate its visibility, then let the selected source determine matches.
                    links = tag_links(True)
                    extra = (session.query(db.Tags.id, db.Tags.name)
                             .join(links, links.c.tag == db.Tags.id).join(db.Books, links.c.book == db.Books.id)
                             .filter(db.Tags.id.in_(ids - names.keys()), visible))
                    names.update((str(code), label) for code, label in extra.distinct())
                if field == "language":
                    translated = isoLanguages.get_language_names(getattr(current_user, "locale", "en")) or {}
                    names = {code: translated.get(label, label) for code, label in names.items()}
        if ids != names.keys():
            raise ValueError("選取的條件已失效或無權存取")
        for key in keys:
            if key in term:
                selected[key] = [{"id": code, "name": names[code]} for code in term[key]]
    kind = source.get("kind")
    if kind in _SOURCES:
        label, model, link, _relation = _SOURCES[kind]
        name = "無"
        if source["id"] != -1:
            row = (session.query(model.name).join(link).join(db.Books)
                   .filter(model.id == source["id"], calibre_db.common_filters()).first())
            if row is None:
                raise ValueError("來源已失效或無權存取")
            name = row[0].replace("|", ",")
        labels["source"] = label + " " + name
    elif kind == "search":
        labels["source"] = "書目搜尋 " + source["term"]
    elif kind:
        labels["source"] = _BUILTINS[kind]
    return selected


def _resolve(raw, *, include_archived=False):
    allowed = set(_FLAGS) | set(_BOUNDS) | set(LIST_FILTERS) | {"source", "advanced"}
    if not isinstance(raw, dict) or raw.keys() - allowed:
        raise ValueError("篩選條件格式無效")
    rules, labels = {}, {}
    for key in _FLAGS:
        if key in raw and type(raw[key]) is not bool:
            raise ValueError("選項格式無效")
        if raw.get(key):
            rules[key] = True
    if rules.get("pages_saved") and not current_user.role_viewer():
        raise ValueError("無權存取收藏頁面")
    for key in _BOUNDS:
        if raw.get(key, "") != "":
            rules[key] = _positive(raw[key], 36500 if key.endswith("_days") else 1000000)
    if "min_pages" in rules or "max_pages" in rules:
        if rules.get("min_pages", 1) > rules.get("max_pages", 1000000):
            raise ValueError("頁數上下限顛倒")
        labels["pages"] = _page_column()
    quick = _text(raw.get("quick", ""))
    if quick:
        rules["quick"] = quick
    state = _text(raw.get("read_state", ""))
    if state:
        if state not in _READ:
            raise ValueError("閱讀狀態無效")
        rules["read_state"] = state
    language = _text(raw.get("book_lang", ""))
    if language:
        if language not in _LANGUAGES:
            raise ValueError("書籍語言無效")
        rules["book_lang"] = language
    if raw.get("stars", "") != "":
        if str(raw["stars"]) not in ("0", "1", "2", "3", "4", "5"):
            raise ValueError("評分無效")
        rules["stars"] = str(raw["stars"])
    source = raw.get("source", {"kind": "all"})
    if not isinstance(source, dict):
        raise ValueError("來源格式無效")
    kind = _text(source.get("kind"))
    if kind == "search":
        term = _text(source.get("term"))
        if (not term or len(term) > 256 or source.keys() - {"kind", "term", "ai_tags"}
                or type(source.get("ai_tags")) is not bool):
            raise ValueError("書目搜尋條件無效")
        rules["source"] = {"kind": kind, "term": term, "ai_tags": source["ai_tags"]}
    elif source.keys() - {"kind", "id"}:
        raise ValueError("來源格式無效")
    elif kind in _SOURCES:
        code = source.get("id")
        rules["source"] = {"kind": kind, "id": -1 if kind != "author" and str(code) == "-1" else _positive(code)}
    elif kind in _BUILTINS:
        rules["source"] = {"kind": kind}
    elif kind not in ("all", "newest"):
        raise ValueError("來源無效")
    term = _advanced(raw.get("advanced", {}), labels)
    selected = _references(term, rules.get("source", {}), labels, include_archived)
    if term:
        rules["advanced"] = term
    return rules, selected, labels


def advanced_values(term):
    rules, selected, labels = _resolve({"advanced": term})
    return rules.get("advanced", {}), selected, labels


def normalize(rules):
    return _resolve(rules)[0]


def choices(rules):
    return _resolve(rules)[1]


def query(rules):
    rules, _, labels = _resolve(rules)
    return _query(rules, labels)


def preview_query(raw):
    """Share a single validation and lookup pass for both the count and description."""
    rules, selected, labels = _resolve(raw)
    if not rules:
        raise ValueError("請至少選擇一項條件")
    return _query(rules, labels), _summary(rules, selected, labels)


def author_condition(match, exact, aliases):
    """Keep new books but drop original credits explicitly reassigned to another author."""
    from . import creator_identity
    data = creator_identity.catalog()
    if data:
        rows = (calibre_db.session.query(db.Books.id, db.Books.uuid, db.Authors.id)
                .select_from(db.Books).join(db.Books.authors).filter(exact, calibre_db.common_filters()))
        reassigned = set()
        for book_id, uuid, author_id in rows:
            original = data["original"].get(str(author_id))
            keys = creator_identity.author_keys(book_id, uuid, data)
            if original and keys and original not in keys:
                reassigned.add(book_id)
        if reassigned:
            match = match & ~db.Books.id.in_(reassigned)
    return or_(match, db.Books.id.in_(aliases)) if aliases else match


def _query(rules, labels, *, include_archived=False):
    from .search import advanced_query, adv_search_read_status

    advanced = rules.get("advanced", {})
    q = advanced_query(advanced, include_archived=True) if include_archived else advanced_query(advanced)
    q = apply_list_filters(q, config.config_read_column, rules)
    source = rules.get("source", {})
    kind = source.get("kind")
    if kind in _SOURCES:
        _label, model, _link, relation = _SOURCES[kind]
        match = ~relation.any() if source["id"] == -1 else relation.any(model.id == source["id"])
        if kind == "author":
            from .creator_identity import author_book_ids
            match = author_condition(match, model.id == source["id"], author_book_ids(source["id"]))
        q = q.filter(match)
    if kind == "search":
        from . import search_exact
        # Smart shelves re-evaluate catalog terms locally, never a user's cached semantic ranking.
        title = search_exact.title_phrase(source["term"])
        if title:
            q = q.filter(func.instr(func.cw_fold(db.Books.title), title) > 0)
        else:
            visible = calibre_db.session.query(db.Books.id).filter(calibre_db.common_filters())
            exact = search_exact.resolve(source["term"], lambda: visible, source["ai_tags"])
            ids = set(exact.ids)
            if not exact.strict:
                # Include SQL-only matches (notably configured text columns) and engine literal hits.
                catalog = calibre_db.search_query(source["term"], config).with_entities(db.Books.id)
                ids.update(key for key, in catalog)
                ids.update(search_exact.literal_tail(source["term"], visible, ids))
            q = q.filter(db.Books.id.in_(ids))
    if kind in ("read", "unread"):
        q = q.filter(adv_search_read_status(str(kind == "read")))
    books = db.Books
    now = datetime.utcnow()
    if "added_days" in rules:
        q = q.filter(books.timestamp >= now - timedelta(days=rules["added_days"]))
    shelf = ub.PersonalShelf
    later = kind == "personal-later" or rules.get("later") or "later_days" in rules
    favorite = kind == "personal-favorite" or rules.get("favorite")
    if favorite or later:
        matches = q.session.query(shelf.book_id).filter(shelf.user_id == int(current_user.id))
        if favorite:
            matches = matches.filter(shelf.favorite_at.isnot(None))
        if later:
            matches = matches.filter(shelf.later_at.isnot(None))
        if "later_days" in rules:
            matches = matches.filter(shelf.later_at <= now - timedelta(days=rules["later_days"]))
        q = q.filter(books.id.in_(matches))
    if rules.get("pages_saved"):
        saved = ub.PageFavorite
        q = q.filter(q.session.query(saved.id).filter(saved.user_id == int(current_user.id), saved.book_id == books.id,
                                                       saved.book_uuid == books.uuid).exists())
    if "pages" in labels:
        column = labels["pages"]
        pages = q.session.query(column.book).filter(column.value >= rules.get("min_pages", 1))
        if "max_pages" in rules:
            pages = pages.filter(column.value <= rules["max_pages"])
        q = q.filter(books.id.in_(pages))
    if rules.get("multi_author"):
        link = db.books_authors_link.c
        q = q.filter(books.id.in_(q.session.query(link.book).group_by(link.book)
                                  .having(func.count(func.distinct(link.author)) > 1)))
    return q.with_entities(books).distinct()


def summary(rules):
    return _summary(*_resolve(rules))


def advanced_history_summary(term, selected, labels):
    """Reuse resolved names in a stable order even when replaying serialized filters."""
    def priority(key):
        return (1 if key.startswith("include_") else 2 if key.startswith("exclude_") else 0, key)

    ordered = {key: term[key] for key in sorted(term, key=priority)}
    choices = {key: sorted(rows, key=lambda row: row["name"]) for key, rows in selected.items()}
    return _summary({"advanced": ordered}, choices, labels)


def _summary(rules, selected, labels):
    parts = [labels["source"]] if "source" in labels else []
    if "quick" in rules:
        parts.append("關鍵字 " + rules["quick"])
    if "read_state" in rules:
        parts.append(_READ[rules["read_state"]])
    if "book_lang" in rules:
        parts.append("書籍語言 " + _LANGUAGES[rules["book_lang"]])
    if "stars" in rules:
        parts.append("未評分" if rules["stars"] == "0" else rules["stars"] + " 星")
    parts.extend(name for key, name in _FLAGS.items() if rules.get(key))
    parts.extend(fmt.format(rules[key]) for key, fmt in _BOUNDS.items() if key in rules)
    for key, value in rules.get("advanced", {}).items():
        if key in selected:
            prefix, field = key.split("_", 1)
            parts.append(("排除" if prefix == "exclude" else "") + _FIELDS[field] + " " +
                         "、".join(row["name"] for row in selected[key]))
        elif key == "ai_tags":
            if value == "1":
                parts.append("納入 AI 辨識標籤")
        elif key == "read_status":
            parts.append("已讀" if value == "True" else "未讀")
        elif key != "shelf_uuids":
            parts.append((_TEXT.get(key) or labels[key]) + " " + value)
    return " · ".join(parts)
