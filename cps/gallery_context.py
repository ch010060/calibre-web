"""Per-account gallery data. Keep discovery off the initial book request."""
from datetime import datetime

from flask import url_for
from flask_login import current_user

from . import advanced_preferences, collections_view, config, creator_identity, home_history, home_ranking, personal_home, ub
from .cover_cache import cover_version
from .language_badges import enabled_languages, selected_language


_TOPICS = {"原作", "角色", "女性", "男性", "混合", "主題", "場景", "畫風",
           "parody", "character", "female", "male", "mixed"}


def _positions(visible):
    """Use the same completed, queued-again and rereading states as the shelf."""
    keys = list(visible)
    shelves = {}
    for start in range(0, len(keys), 800):
        rows = ub.session.query(ub.PersonalShelf).filter_by(user_id=current_user.id).filter(
            ub.PersonalShelf.book_id.in_(keys[start:start + 800]))
        shelves.update((r.book_id, r) for r in rows)
    empty = ub.PersonalShelf()
    entries = {key: shelves.get(key, empty) for key in keys}
    return collections_view._summary(entries, visible=visible), {k for k, row in shelves.items() if row.later_at}


def summary(book, fmt):
    """The caller has already checked access to this specific book and format."""
    if current_user.is_anonymous or not current_user.role_viewer() or fmt not in home_history.FORMATS:
        return None
    states, _ = _positions({book.id: {"formats": [fmt]}})
    row = states[book.id]
    last = row["last"]
    return dict(status=row["status"], page=row["page"], total=row["total"],
                when=None if last == datetime.min else last.isoformat() + "Z")


def _similar(book, candidates, index):
    """Two specific, visible topic tags across authors. Never fill with generic matches."""
    prefs = advanced_preferences.gallery_tags(book.tags)
    allowed = {t["id"] for t in prefs["tags"] if not t["hidden"] and t["group"].casefold() in _TOPICS}
    topics = {home_ranking._normal(t.name): t.name for t in book.tags if str(t.id) in allowed}
    # Broad tags alone do not explain a match. Allow small libraries to have a few repeats.
    limit = max(6, len(index.ids) // 10)
    tags = {t for t in topics if 2 <= len(index.by_tag.get(t, ())) <= limit}
    if len(tags) < 2:
        return {}
    matches = {}
    for key in candidates:
        common = tags & index.tags[key]
        if len(common) >= 2:
            matches[key] = sorted(common, key=lambda t: (len(index.by_tag[t]), t))
    # candidates is newest first, preserving that order for tied matches.
    best = sorted(matches, key=lambda k: -len(matches[k]))[:6]
    return {key: " · ".join(topics[t] for t in matches[key][:2]) for key in best}


def _details(item, hidden):
    from scripts.discovery_cache import book_kind
    tags = [t for t in item["tags"] if home_ranking._normal(t) not in hidden]
    return dict(author="、".join(a.replace("|", ",") for a in item["authors"]
                               if not home_ranking.is_generic_author(a)),
                lang=next(iter(item["languages"]), ""), kind=book_kind(tags, item["title"]))


def _priority(key, states, later):
    status = states[key]["status"]
    if key in later and status != "done":
        return 0
    if status in ("reading", "rereading"):
        return 1
    return 3 if status == "done" else 2


def _select_page(result, lanes, visible, hidden, filters):
    """Filter every authorized result, but only decorate the requested page."""
    from scripts.discovery_cache import normalize
    counts = {key: len(rows) for key, rows in lanes.items()}
    lane = filters["lane"] or next((key for key, count in counts.items() if count), "same")
    languages, kinds = set(), set()
    query = normalize(filters["q"])
    selected = []
    for key, reason in lanes[lane]:
        item = visible[key]
        info = _details(item, hidden)
        if info["lang"]:
            languages.add(info["lang"])
        kinds.add(info["kind"])
        if filters["lang"] and filters["lang"] != info["lang"]:
            continue
        if filters["kind"] and filters["kind"] != info["kind"]:
            continue
        if query and query not in normalize(item["title"] + " " + info["author"]):
            continue
        selected.append((key, reason))

    positions = None
    if filters["sort"] == "title":
        selected.sort(key=lambda row: normalize(visible[row[0]]["title"]))
    elif filters["sort"] == "pages":
        counts_by_id = {}
        for start in range(0, len(selected), 800):
            counts_by_id.update(collections_view._page_counts([k for k, _ in selected[start:start + 800]]))
        selected.sort(key=lambda row: -counts_by_id.get(row[0], 0))
    elif lane == "authors" and selected:
        positions = _positions({key: visible[key] for key, _ in selected})
        selected.sort(key=lambda row: _priority(row[0], *positions))
    size = 24
    pages = max(1, (len(selected) + size - 1) // size)
    page = min(filters["page"], pages)
    result.update(lane=lane, counts=counts, total=len(selected), page=page, pages=pages,
                  languages=sorted(languages), kinds=sorted(kinds))
    return selected[(page - 1) * size:page * size], positions


def related(book, *, snapshot=None, offset=0, limit=6, include_ai=True, filters=None):
    """Reuse the shared metadata index, never its homepage exploration fallback."""
    result = dict(authors=[], similar=[])
    if filters:
        result = dict(books=[], counts=dict(same=0, similar=0, authors=0), total=0,
                      lane=filters["lane"] or "same", page=1, pages=1, languages=[], kinds=[])
    elif snapshot:
        result.update(same=[], more=dict(same=False, similar=False))
    if current_user.is_anonymous or not current_user.role_viewer():
        return result
    visible, index, _ = personal_home._visible()
    if book.id not in visible:
        return result
    if snapshot:
        from scripts.discovery_input import for_reader, user_scope
        allowed, hidden, blocked = user_scope(visible)
        if book.id in blocked or book.id not in allowed or allowed[book.id] != book.uuid or offset >= len(allowed):
            return result
    else:
        blocked = {r.book_id for r in ub.session.query(ub.HomeSignal).filter_by(user_id=current_user.id)
                   if r.dismissed or r.reduced or r.hidden}
    credits = visible[book.id]["author_keys"]
    directory = creator_identity.catalog() if credits else None
    if directory:
        names = {k: directory["profiles"][k]["name"] for k in credits if k in directory["profiles"]}
    else:
        names = {a.id: a.name.replace("|", ",") for a in book.authors if not home_ranking.is_generic_author(a.name)}
    groups = {author: [k for k in index.by_author.get(author if directory else f"a{author}", ())
                       if k != book.id and k in visible and k not in blocked] for author in names}
    if snapshot and len(groups) > 1:
        # One author lane even for anthologies. Preserve distinct creator pages in the byline.
        groups = {"authors": list(dict.fromkeys(k for keys in groups.values() for k in keys))}
        names = {"authors": "、".join(names.values())}
    excluded = blocked.union(*groups.values())
    lanes = None
    if snapshot:
        lanes = for_reader(snapshot, book.id, include_ai=include_ai, limit=len(allowed) if filters else limit + 1,
                           offset=offset, access=(allowed, hidden, excluded))
    if lanes is None:
        if offset:
            return result
        others = [k for k in visible if k != book.id and k not in excluded]
        lanes = dict(same=[], similar=list(_similar(book, others, index).items()))
    if offset:
        groups = {}
    positions = None
    if filters:
        lanes["authors"] = [(k, "同作者") for keys in groups.values() for k in keys]
        selected, positions = _select_page(result, lanes, visible, hidden, filters)
        candidates = {k for k, _ in selected}
    else:
        for lane, rows in lanes.items():
            if snapshot:
                result["more"][lane] = len(rows) > limit
                lanes[lane] = rows[:limit]
        candidates = {k for rows in lanes.values() for k, _ in rows}.union(*groups.values())
    if not candidates:
        return result
    states, later = positions or _positions({key: visible[key] for key in candidates})
    badges = enabled_languages(current_user)

    def priority(key):
        return _priority(key, states, later)

    def card(key, reason=""):
        item = visible[key]
        state = states[key]
        row = dict(id=key, title=item["title"], pages=state["total"], page=state["page"],
                    status=state["status"], later=key in later, reason=reason,
                    language=selected_language(item["languages"], badges),
                    url=url_for("web.show_book", book_id=key),
                    cover=url_for("web.get_cover", book_id=key, resolution="sm",
                                  c=cover_version(config, item["path"], item["modified"])))

        if snapshot:
            row.update(_details(item, hidden))
        return row

    if filters:
        result["books"] = [card(k, reason) for k, reason in selected]
        return result
    result["authors"] = [dict(id=author, name=names[author], count=len(keys),
                              books=[card(k) for k in sorted(keys, key=priority)[:24]])
                         for author, keys in groups.items() if keys]
    for lane in lanes if snapshot else ("similar",):
        result[lane] = [card(k, reason) for k, reason in lanes[lane]]
    return result
