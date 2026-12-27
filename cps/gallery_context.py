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


def related(book):
    """Reuse the shared metadata index, never its homepage exploration fallback."""
    empty = dict(authors=[], similar=[])
    if current_user.is_anonymous or not current_user.role_viewer():
        return empty
    visible, index, _ = personal_home._visible()
    if book.id not in visible:
        return empty
    blocked = {r.book_id for r in ub.session.query(ub.HomeSignal).filter_by(user_id=current_user.id)
               if r.dismissed or r.reduced or r.hidden}
    blocked.add(book.id)
    credits = visible[book.id]["author_keys"]
    directory = creator_identity.catalog() if credits else None
    if directory:
        names = {k: directory["profiles"][k]["name"] for k in credits if k in directory["profiles"]}
    else:
        names = {a.id: a.name.replace("|", ",") for a in book.authors if not home_ranking.is_generic_author(a.name)}
    groups = {key: [] for key in names}
    others = []
    for key, item in visible.items():
        if key in blocked:
            continue
        authors = {author for author in names if (author if directory else f"a{author}") in index.authors[key]}
        for author in authors:
            groups[author].append(key)
        if not authors:
            others.append(key)
    matches = _similar(book, others, index)
    candidates = set(matches).union(*groups.values())
    if not candidates:
        return empty
    states, later = _positions({key: visible[key] for key in candidates})
    badges = enabled_languages(current_user)

    def priority(key):
        status = states[key]["status"]
        if key in later and status != "done":
            return 0
        if status in ("reading", "rereading"):
            return 1
        return 3 if status == "done" else 2

    def card(key, reason=""):
        item = visible[key]
        state = states[key]
        return dict(id=key, title=item["title"], pages=state["total"], page=state["page"],
                    status=state["status"], later=key in later, reason=reason,
                    language=selected_language(item["languages"], badges),
                    url=url_for("web.show_book", book_id=key),
                    cover=url_for("web.get_cover", book_id=key, resolution="sm",
                                  c=cover_version(config, item["path"], item["modified"])))

    authors = [dict(id=author, name=names[author], count=len(keys),
                    books=[card(k) for k in sorted(keys, key=priority)[:24]])
               for author, keys in groups.items() if keys]
    return dict(authors=authors, similar=[card(k, reason) for k, reason in matches.items()])
