"""Account-owned advanced search settings. Only criteria are persisted, never book lists."""

from collections import defaultdict
from functools import lru_cache
import re
import secrets
import unicodedata

from flask_login import current_user
from opencc import OpenCC
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import calibre_db, db, smart_filters, ub


# Some unqualified work names contain colons. Only split known namespaces.
_GROUPS = frozenset(("分類", "類型", "角色", "原作", "女性", "男性", "混合", "其他", "翻譯者", "雜誌",
                     "語言", "主題", "場景", "畫風", "category", "format", "character", "parody", "female",
                     "male", "mixed", "other", "translator", "magazine", "language", "artist", "group"))
_MUTATIONS = ("settings", "save", "rename", "move", "pin", "delete")


class StaleSettings(Exception):
    """An edit was based on an older version of this account's settings."""


def _tag(code, name, count):
    parts = re.split("[:：]", name, maxsplit=1)
    if len(parts) == 2 and parts[0].strip().casefold() in _GROUPS and parts[1].strip():
        group, label = (part.strip() for part in parts)
    else:
        group, label = "未分組", name
    return dict(id=str(code), name=name, count=count, group=group, label=label)


def catalog():
    link = smart_filters.tag_links(True)
    manual = link.c.get("manual_book", link.c.book)
    rows = (calibre_db.session.query(db.Tags.id, db.Tags.name, func.count(func.distinct(db.Books.id)),
                                     func.count(func.distinct(manual)))
            .select_from(db.Tags).join(link, link.c.tag == db.Tags.id).join(db.Books, link.c.book == db.Books.id)
            .filter(calibre_db.common_filters()).group_by(db.Tags.id).order_by(db.Tags.name))
    return [dict(_tag(code, name, count), manualCount=original) for code, name, count, original in rows]


def _counts(term, include_ai=False):
    """One query for all possible next tags, with no query per tag or selected step."""
    from .search import advanced_query

    filters = dict(term)
    include = filters.pop("include_tag", [])
    exclude = filters.pop("exclude_tag", [])
    base = advanced_query(filters).with_entities(db.Books.id.label("book_id")).distinct().subquery()
    link = smart_filters.tag_links(include_ai)
    rows = (calibre_db.session.query(base.c.book_id, link.c.tag)
            .select_from(base).outerjoin(link, link.c.book == base.c.book_id))
    visible = set()
    by_tag = defaultdict(set)
    for book_id, tag_id in rows:
        visible.add(book_id)  # Includes books without any tags.
        if tag_id is not None:
            by_tag[str(tag_id)].add(book_id)
    steps = [len(visible)]
    for code in include:
        visible.intersection_update(by_tag[code])
        steps.append(len(visible))
    for code in exclude:
        visible.difference_update(by_tag[code])
        steps.append(len(visible))
    counts = {key: len(books & visible) for key, books in by_tag.items()}
    return dict(total=len(visible), counts=counts, steps=steps)


def _required(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 80 or "\x00" in value:
        raise ValueError
    return value.strip()


def _boolean(value):
    if type(value) is not bool:
        raise ValueError
    return value


@lru_cache(maxsize=1)
def _converter():
    return OpenCC("t2s")


def _normalize(text, fold):
    text = unicodedata.normalize("NFKC", text).casefold()
    return _converter().convert(text) if fold else text


def _read(session=None):
    session = ub.session if session is None else session
    row = (session.query(ub.AdvancedPreferences).filter_by(user_id=int(current_user.id))
           .populate_existing().one_or_none())
    if row:
        return row.revision, row.settings
    # Legacy values are read on demand. Opening the form never migrates or writes data.
    legacy = (current_user.preferred_tags or "").split(",")
    names = list(dict.fromkeys(value.strip() for value in legacy if value.strip()))
    return "0", dict(pins=names, rules=[], fold=True, scope="name", presets=[])


def _pin_ids(tags, settings):
    ids = {t["name"]: t["id"] for t in tags}
    return [ids[name] for name in settings["pins"] if name in ids]


def _preview(tags, settings):
    rules = settings["rules"]
    if not rules:
        return dict(hidden=[], matches=[])
    key = "name" if settings["scope"] == "full" else "label"
    titles = [(tag["id"], _normalize(tag[key], settings["fold"])) for tag in tags]
    matches = []
    hidden = set()
    for rule in rules:
        token = _normalize(rule["text"], settings["fold"])
        hits = [code for code, title in titles if token in title]
        matches.append(hits)
        if rule["enabled"]:
            hidden.update(hits)
    hidden.difference_update(_pin_ids(tags, settings))
    return dict(hidden=sorted(hidden), matches=matches)


def _personal(tags, revision, settings):
    pins = _pin_ids(tags, settings)
    presets = [{key: row[key] for key in ("id", "name", "pinned")} for row in settings["presets"]]
    return dict(revision=revision, pins=pins, missing=len(settings["pins"]) - len(pins),
                rules=settings["rules"], scope=settings["scope"], fold=settings["fold"],
                hidden=_preview(tags, settings)["hidden"], presets=presets)


def initial(tags):
    if not current_user.is_anonymous and current_user.is_authenticated:
        return _personal(tags, *_read())
    return None


def gallery_tags(rows):
    """Use only this book's loaded tags; counts are fetched on opening the picker."""
    if current_user.is_anonymous or not current_user.is_authenticated:
        return None
    tags = [_tag(row.id, row.name, 0) for row in rows]
    revision, state = _read()
    hidden = set(_preview(tags, state)["hidden"])
    pins = {key: index for index, key in enumerate(_pin_ids(tags, state))}
    tags.sort(key=lambda tag: pins.get(tag["id"], len(pins)))
    return dict(revision=revision, tags=[
        dict(id=t["id"], group=t["group"], label=t["label"], hidden=t["id"] in hidden,
             pinned=t["id"] in pins) for t in tags
    ])


def _settings(data, tags, state):
    scope = data.get("scope")
    raw = data.get("rules")
    pins = data.get("pins")
    if scope not in ("name", "full") or not isinstance(raw, list) or len(raw) > 100:
        raise ValueError
    names = {t["id"]: t["name"] for t in tags}
    if not isinstance(pins, list) or any(not isinstance(key, str) or key not in names for key in pins):
        raise ValueError
    selected = [names[key] for key in dict.fromkeys(pins)]
    if not _boolean(data.get("clear_missing", False)):
        available = set(names.values())
        selected.extend(name for name in state["pins"] if name not in available)
    rules = []
    for rule in raw:
        if not isinstance(rule, dict):
            raise ValueError
        rules.append(dict(text=_required(rule.get("text")), enabled=_boolean(rule.get("enabled"))))
    return dict(state, pins=selected, rules=rules, fold=_boolean(data.get("fold")), scope=scope)


def _preset(presets, key):
    for row in presets:
        if row["id"] == key:
            return row
    raise ValueError


def _edit_presets(data, state):
    action = data["action"]
    presets = [dict(row) for row in state["presets"]]
    if action == "save" and not data.get("id"):
        if len(presets) >= 100:
            raise ValueError
        item = dict(id=secrets.token_urlsafe(12))
        presets.insert(0, item)
    else:
        item = _preset(presets, data.get("id"))
    if action in ("save", "rename"):
        name = _required(data.get("name"))
        if any(p is not item and p["name"].casefold() == name.casefold() for p in presets):
            raise ValueError
        item["name"] = name
    if action == "save":
        term = smart_filters.advanced_values(data.get("values"))[0]
        if not term:
            raise ValueError
        item["values"] = term
    if action in ("save", "pin"):
        item["pinned"] = _boolean(data.get("pinned"))
    if action == "delete":
        presets.remove(item)
    if action == "move":
        i = presets.index(item)
        direction = data.get("direction")
        if direction not in ("up", "down"):
            raise ValueError
        j = i + (1 if direction == "down" else -1)
        if 0 <= j < len(presets) and presets[j]["pinned"] == item["pinned"]:
            presets[i], presets[j] = presets[j], presets[i]
    presets.sort(key=lambda p: not p["pinned"])
    return dict(state, presets=presets)


def _write(revision, settings):
    uid = int(current_user.id)
    model = ub.AdvancedPreferences
    token = secrets.token_urlsafe(16)
    try:
        if revision == "0":
            ub.session.add(model(user_id=uid, revision=token, settings=settings))
        else:
            updated = (ub.session.query(model).filter_by(user_id=uid, revision=revision)
                       .update({"settings": settings, "revision": token}, synchronize_session=False))
            if not updated:
                ub.session.rollback()
                raise StaleSettings
        ub.session.commit()
    except IntegrityError as error:
        ub.session.rollback()
        raise StaleSettings from error
    return token


def dispatch(data):
    action = data.get("action")
    if action == "counts":
        values = data.get("values")
        term = smart_filters.advanced_values(values)[0]
        # The initial picker also needs source-aware counts before any tag is selected.
        return _counts(term, values.get("ai_tags") == "1")
    if action == "describe":
        query, summary = smart_filters.preview_query({"advanced": data.get("values")})
        return dict(summary=summary, total=query.with_entities(db.Books.id).distinct().count())
    revision, state = _read()
    if action == "load":
        from .search import extend_search_term

        preset = _preset(state["presets"], data.get("id"))
        term, selected, labels = smart_filters.advanced_values(preset["values"])
        summary = extend_search_term(term, selected, labels)
        term.pop("shelf_uuids", None)
        return dict(values=term, summary=summary)
    if action not in _MUTATIONS and action != "preview":
        raise ValueError
    if action != "preview" and data.get("revision") != revision:
        raise StaleSettings
    tags = catalog()
    if action in ("settings", "preview"):
        state = _settings(data, tags, state)
        if action == "preview":
            return _preview(tags, state)
    else:
        state = _edit_presets(data, state)
    return dict(personal=_personal(tags, _write(revision, state), state))
