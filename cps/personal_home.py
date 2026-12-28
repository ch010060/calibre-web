"""Personal comic shelves. Keep the shared metadata index free of account data."""
import json
import os
import re
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import islice

from flask import abort, jsonify, make_response, request, url_for
from flask_babel import gettext as _
from flask_login import current_user
from sqlalchemy import func, text

from . import calibre_db, config, creator_identity, db, home_history, personal_shelves, ub
from .cover_cache import cover_version
from .helper import edit_book_read_status
from .home_ranking import Index, is_generic_author
from .language_badges import enabled_languages, selected_language
from .render_template import render_title_template

_DEFAULTS = dict(reading=True, later=True, suggested=True, added=True, favorite=False, recent=False)
_DEVICES = ("desktop", "tablet", "phone")
_PREVIEW = 24
_MAX_COLUMNS = 12
_MAX_IDS = 60


def _valid_width(width):
    # An explicit zero selects the responsive standard even with a legacy density.
    return type(width) is int and (width == 0 or 112 <= width <= 4096)


def _sizes():
    saved = (current_user.view_settings or {}).get("personal_home")
    sizes = saved.get("sizes") if isinstance(saved, dict) else None
    if not isinstance(sizes, dict):
        return {}
    return {k: v for k, v in sizes.items() if k in _DEVICES and _valid_width(v)}


def _size(value):
    if (not isinstance(value, dict) or value.get("device") not in _DEVICES
            or not _valid_width(value.get("width"))):
        abort(400)
    return value["device"], value["width"]


def _save_preferences(settings=None, size=None):
    # Patch just the requested paths in SQLite. A stale tab must not overwrite
    # the preferences another device saved after this request loaded the user.
    updates = []
    if settings is not None:
        updates.extend(("$.personal_home.layout", func.json(json.dumps(settings))))
    if size is not None:
        device, width = size
        updates.extend(("$.personal_home.sizes." + device, width))
    table = ub.User.__table__
    views = func.coalesce(func.nullif(table.c.view_settings, "null"), "{}")
    ub.session.execute(table.update().where(table.c.id == current_user.id).values(
        view_settings=func.json_set(views, *updates)))
    ub.session.commit()


def _settings(value):
    if not isinstance(value, dict):
        return None
    order, enabled = value.get("order"), value.get("enabled")
    if not (isinstance(order, list) and all(isinstance(x, str) for x in order)
            and isinstance(enabled, dict) and sorted(order) == sorted(enabled)
            and _DEFAULTS.keys() <= enabled.keys()
            and all(re.fullmatch(r"(smart|manual)-[1-9][0-9]{0,18}", key) for key in enabled.keys() - _DEFAULTS.keys())
            and all(type(v) is bool for v in enabled.values())
            and any(enabled.values()) and type(value.get("focus")) is bool
            and value.get("density") in ("compact", "standard", "large")):
        return None
    return dict(order=order, enabled=enabled, density=value["density"], focus=value["focus"])


def _home_items():
    from . import shelf_center
    return {f"{item['kind']}-{item['id']}": item for item in shelf_center.list_items()}


def _merge_layout(settings, items):
    # The center owns visibility. Keep the chosen order, remove stale references
    # and append shelves newly enabled from the center in their library order.
    enabled = {key: settings["enabled"][key] for key in _DEFAULTS}
    enabled.update({key: True for key, item in items.items() if item["home"]})
    if not any(enabled.values()):
        enabled["reading"] = True
    order = [key for key in settings["order"] if key in enabled]
    ordered = set(order)
    order.extend(key for key in enabled if key not in ordered)
    return dict(settings, enabled=enabled, order=order)


def _save_layout(settings, previous, size=None):
    from . import shelf_center
    items = _home_items()
    active = {key for key, item in items.items() if item["home"]}
    if previous is not None and (not isinstance(previous, list)
                                 or not all(isinstance(key, str) for key in previous)
                                 or sorted(previous) != sorted(active)):
        abort(409)
    requested = settings["enabled"].keys() - _DEFAULTS.keys()
    if not requested.issubset(items):
        abort(400)
    # Older clients only post built-ins. Only an explicit snapshot can remove
    # all custom sections (Restore defaults) without an individual toggle.
    changes = requested if previous is None else active | requested
    for key in changes:
        item = items[key]
        show = settings["enabled"].get(key, False)
        if item["home"] != show:
            shelf_center.set_home(item["kind"], item["id"], show)
    _save_preferences(settings, size)


def _stamp(path):
    try:
        info = os.stat(path)
        return info.st_ino, info.st_size, info.st_mtime_ns
    except FileNotFoundError:
        return None


@lru_cache(maxsize=1)
def _catalog(engine, stamp, wal, creator_revision):
    """Build once per library revision. No archive, image or per-book queries."""
    books = {}
    creators = creator_identity.catalog() if creator_revision else None
    with engine.connect() as connection:
        for key, uuid, title, folder, modified, fmt in connection.execute(text(
                "SELECT b.id, b.uuid, b.title, b.path, b.last_modified, d.format FROM books b JOIN data d ON b.id=d.book "
                "WHERE d.format IN ('CBZ','CBR','CBT') ORDER BY b.timestamp DESC,b.id DESC,d.format DESC")):
            if key not in books:
                books[key] = dict(title=title, formats=[], authors=[], publishers=[], tags=[], types=[],
                                  author_ids=[], languages=[], path=folder, modified=modified, uuid=uuid,
                                  author_keys=creator_identity.author_keys(key, uuid, creators) if creators else ())
            books[key]["formats"].append(fmt.lower())
        for table, field, attr in (("authors", "author", "authors"), ("publishers", "publisher", "publishers"),
                                   ("tags", "tag", "tags"), ("series", "series", "types")):
            # All identifiers are fixed here, never taken from the request.
            sql = (f"SELECT l.book, a.id, a.name FROM books_{table}_link l "
                   f"JOIN {table} a ON l.{field}=a.id")
            for key, item_id, name in connection.execute(text(sql)):
                if attr == "authors" and name == "Unknown":
                    continue
                if key in books and name:
                    books[key][attr].append(name)
                    if attr == "authors" and not is_generic_author(name):
                        books[key]["author_ids"].append(item_id)
        for key, code in connection.execute(text(
                "SELECT l.book, a.lang_code FROM books_languages_link l JOIN languages a ON l.lang_code=a.id")):
            if key in books:
                books[key]["languages"].append(code)
    return books, Index(books)


def _visible():
    path = os.path.join(config.config_calibre_dir, "metadata.db")
    books, ranking = _catalog(calibre_db.engine, _stamp(path), _stamp(path + "-wal"), creator_identity.revision())
    # Reapply account limits and archive visibility even when the index is warm.
    visible = {row[0] for row in calibre_db.session.query(db.Books.id).filter(calibre_db.common_filters())}
    return {k: v for k, v in books.items() if k in visible}, ranking, books.keys() - visible


class _Home:
    def __init__(self):
        self.books, self.ranking, self.blocked = _visible()
        self.badges = enabled_languages(current_user)
        uid = current_user.id
        saved = (current_user.view_settings or {}).get("personal_home")
        self.settings = _settings(saved.get("layout") if isinstance(saved, dict) else None) or dict(
            order=list(_DEFAULTS), enabled=_DEFAULTS, density="standard", focus=False)
        self.rows = home_history.records(uid, self.books)
        self.latest = {row["book_id"]: row for row in reversed(self.rows)}
        self.signals = {s.book_id: s for s in ub.session.query(ub.HomeSignal).filter_by(user_id=uid)
                        if s.book_id in self.books}
        self.hidden = {k for k, s in self.signals.items() if s.hidden}
        self.blocked.update(self.latest)
        self.blocked.update(k for k, s in self.signals.items() if s.dismissed or s.reduced)
        self.ids = {}
        self.custom = {}

    def card(self, key, row=None, reason=""):
        book = self.books[key]
        row = row or self.latest.get(key, {})
        fmt = row.get("format")
        if fmt not in book["formats"]:
            fmt = book["formats"][0]
        date = row.get("when")
        finished = row.get("finished", False)
        page = row.get("page")
        author = book["author_ids"]
        keys = book["author_keys"]
        author_url = None
        if keys:
            author_url = url_for("web.creator_directory", who=keys[0])
        elif author:
            author_url = url_for("web.books_list", data="author", sort_param="stored", book_id=author[0])
        return dict(id=key, title=book["title"], author="、".join(book["authors"]).replace("|", ","),
                    publisher="、".join(book["publishers"]), type="、".join(book["types"]),
                    language=selected_language(book["languages"], self.badges),
                    cover=url_for("web.get_cover", book_id=key, resolution="lg",
                                  c=cover_version(config, book["path"], book["modified"])),
                    gallery=url_for("web.show_book", book_id=key),
                    reader=url_for("web.read_book", book_id=key, book_format=fmt,
                                   p=1 if finished else None) if current_user.role_viewer() else None,
                    authorUrl=author_url,
                    page=page, total=row.get("total"), finished=finished, hidden=key in self.hidden,
                    when=date.isoformat() + "Z" if date else None, reason=reason)

    def _custom_shelves(self):
        from . import shelf_center
        items = _home_items()
        self.settings = _merge_layout(self.settings, items)
        result = {}
        for name, item in items.items():
            self.custom[name] = {field: item[field] for field in ("kind", "name", "url")}
            if not item["home"]:
                continue
            try:
                query = shelf_center.book_query(item)
            except ValueError:
                # A removed filter target must not break the rest of the home page.
                result[name] = []
                continue
            query = query.with_entities(db.Books.id).filter(
                db.Books.data.any(db.Data.format.in_(("CBZ", "CBR", "CBT"))))
            preview = [key for key, in query.limit(_PREVIEW) if key in self.books]
            self.blocked.update(preview)
            result[name] = [self.card(key) for key in preview]
        return result

    def shelves(self, include_custom=True):
        from .creator_follows import home_arrivals

        result = self._custom_shelves() if include_custom else {}
        enabled = self.settings["enabled"]
        recent = list(dict.fromkeys(row["book_id"] for row in self.rows))
        self.ids = personal_shelves.ids(current_user.id, self.books)
        self.ids["reading"] = personal_shelves.in_progress(self.rows, self.hidden)
        self.ids["recent"] = recent[:12]
        # Exclude full memberships, even for hidden shelves and books beyond the preview.
        self.blocked.update(self.ids["favorite"], self.ids["later"])
        added = list(islice(self.books, _PREVIEW))
        if enabled["suggested"] and enabled["added"]:
            # On small shelves keep a full row of arrivals while reserving
            # candidates for recommendations. Stop after one spare row.
            spare = sum(1 for _ in islice((key for key in islice(self.books, _PREVIEW, None)
                                           if key not in self.blocked), _MAX_COLUMNS))
            while len(added) > _MAX_COLUMNS and spare < _MAX_COLUMNS:
                spare += added.pop() not in self.blocked
        self.ids["added"] = added
        display = self.ids.copy()
        if enabled["reading"]:
            shown = set(display["reading"][:_PREVIEW])
            display["later"] = [key for key in display["later"] if key not in shown]
        self.counts = {name: len(keys) for name, keys in display.items()}
        arrivals = home_arrivals(self.books)
        if arrivals:
            self.counts["arrivals"] = len(arrivals)
            result["arrivals"] = [self.card(k) for k in arrivals[:_PREVIEW]]
            self.blocked.update(arrivals[:_PREVIEW])
        self.counts["started"] = len(self.ids["later"]) - self.counts["later"]
        for name, keys in display.items():
            preview = keys[:_PREVIEW] if enabled[name] else []
            self.blocked.update(preview)
            result[name] = [self.card(k) for k in preview]
        return result

    def _profile(self):
        """Reserve room for explicit preferences even after a long reading session."""
        recent = {}
        for row in self.rows:
            key = row["book_id"]
            if key in self.hidden or (not row["finished"] and (row["page"] or 0) <= 1):
                continue
            if key in recent:
                recent[key] = .9
            elif row["finished"]:
                recent[key] = .75
            elif row["total"] and row["page"] * 2 >= row["total"]:
                recent[key] = .4
            else:
                recent[key] = .1
        weights = dict(list(recent.items())[:3])
        for name, strength in (("favorite", 1.), ("later", .45)):
            for key in self.ids[name]:
                if key not in weights:
                    weights[key] = max(strength, recent.get(key, 0))
                    break
        for key, strength in recent.items():
            if len(weights) >= 5:
                break
            weights.setdefault(key, strength)
        for name, strength in (("favorite", 1.), ("later", .45)):
            for key in self.ids[name]:
                if key in weights or len(weights) < 5:
                    weights[key] = max(strength, weights.get(key, 0))
        return weights

    def picks(self, similar=None, offset=0, exclude=()):
        if not self.ids:
            # At the request limit the browser may have truncated shelf previews.
            self.shelves(include_custom=similar is None and len(exclude) >= _MAX_IDS)
        weights = {similar: 1.} if similar is not None else self._profile()
        now = datetime.utcnow()
        exposures = {k: max(0, s.impressions - (now - s.last_shown).days)
                     for k, s in self.signals.items() if s.last_shown}
        reduced = {k for k, s in self.signals.items() if s.reduced}
        picks = self.ranking.recommend(weights, self.blocked.union(exclude), exposures=exposures,
                                       reduced=reduced, offset=offset, limit=6 if similar is not None else _MAX_COLUMNS,
                                       weights=weights)
        return [self.card(key, reason=reason) for key, reason, score in picks if key in self.books]


def _history_cards(home):
    return [home.card(r["book_id"], r) for r in home.rows]


def render(history=False):
    if current_user.is_anonymous:
        abort(403)
    home = _Home()
    if not home.books and not history:
        return None
    shelves = {} if history else home.shelves()
    if not history and home.settings["enabled"]["suggested"]:
        shelves["suggested"] = home.picks()
    payload = dict(view="history" if history else "home", account=current_user.id, homeUrl=url_for("web.index"),
                   booksUrl=url_for("web.books_list", data="newest", sort_param="stored"),
                   historyUrl=url_for("web.reading_history"), actionUrl=url_for("web.home_action"),
                   settings=home.settings, sizes=_sizes(), shelves=shelves, custom=home.custom,
                   counts={} if history else home.counts,
                   lists=dict(favorite=url_for("web.shelf_center", tab="favorite"),
                              later=url_for("web.shelf_center", tab="later"),
                              reading=url_for("web.books_list", data="personal-reading", sort_param="stored")),
                   history=_history_cards(home) if history else [])
    response = make_response(render_title_template("personal_home.html", payload=payload,
                             page="reading_history" if history else "personal_home",
                             title=_("Reading History") if history else _("Home")))
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _ids(value):
    if not isinstance(value, list) or len(value) > _MAX_IDS or any(type(i) is not int for i in value):
        abort(400)
    return set(value)


def _signal(keys, command):
    # Each upsert touches only its own fields. Lazy exposures must not undo an
    # explicit hide/dismiss made from another tab on the same account.
    table = ub.HomeSignal.__table__
    now = datetime.utcnow()
    with ub.session.get_bind().begin() as connection:
        for key in keys:
            match = (table.c.user_id == current_user.id) & (table.c.book_id == key)
            connection.execute(table.insert().prefix_with("OR IGNORE").values(
                user_id=current_user.id, book_id=key))
            if command == "expose":
                row = connection.execute(table.select().where(match)).first()
                if row.last_shown and now - row.last_shown < timedelta(minutes=10):
                    continue
                age = (now - row.last_shown).days if row.last_shown else 0
                count = max(0, row.impressions - age)
                values = dict(impressions=min(10, count + 1), last_shown=now)
            elif command == "dismiss":
                values = dict(dismissed=True)
            elif command == "reduce":
                values = dict(reduced=True)
            else:
                values = dict(hidden=command == "hide")
            connection.execute(table.update().where(match).values(**values))


def _offset(data):
    offset = data.get("offset", 0)
    if type(offset) is not int or not 0 <= offset <= 1000000:
        abort(400)
    return offset


def _batch_picks(home, data, exclude):
    """Relax the oldest visible batch only on exhaustion, never an account or shelf exclusion."""
    offset = _offset(data)
    batches = data.get("batches", [])
    if not isinstance(batches, list) or len(batches) > 3:
        abort(400)
    recent = [_ids(batch) for batch in batches]
    if any(len(batch) > _MAX_COLUMNS for batch in batches):
        abort(400)
    if data["action"] == "shelves" and "retain" in data:
        retain = data["retain"]
        if (len(_ids(retain)) != len(retain) or len(retain) > _MAX_COLUMNS
                or any(key <= 0 for key in retain) or data.get("account") != current_user.id):
            abort(400)
        # Keep newly favorited or started books in this batch, subject to fresh visibility and feedback.
        removed = {key for key, signal in home.signals.items() if signal.dismissed or signal.reduced or signal.hidden}
        cards = [home.card(key, reason="探索書庫") for key in retain if key in home.books and key not in removed]
        if cards:
            return cards
    # On refresh the newest batch is still on screen. On a shelf sync all are past batches.
    keep = 1 if data["action"] == "refresh" else 0
    while True:
        books = home.picks(offset=offset, exclude=exclude.union(*recent))
        if books or len(recent) <= keep:
            return books
        recent.pop()


def action():
    data = request.get_json(silent=True)
    if current_user.is_anonymous:
        abort(403)
    if not isinstance(data, dict):
        abort(400)
    command = data.get("action")
    # A tab opened before an account switch must not read or write the new user's preferences.
    if data.get("account", current_user.id) != current_user.id:
        abort(409)
    if command == "history":
        response = jsonify(history=_history_cards(_Home()))
        response.headers["Cache-Control"] = "private, no-store"
        return response
    if command == "sizes":
        return jsonify(sizes=_sizes())
    if command == "shelves":
        home = _Home()
        shelves = home.shelves()
        if home.settings["enabled"]["suggested"]:
            shelves["suggested"] = _batch_picks(home, data, set())
        response = jsonify(shelves=shelves, custom=home.custom, counts=home.counts,
                           settings=home.settings, sizes=_sizes())
        response.headers["Cache-Control"] = "private, no-store"
        return response
    if command == "size":
        _save_preferences(size=_size(data))
    elif command == "settings":
        settings = _settings(data.get("settings"))
        if not settings:
            abort(400)
        _save_layout(settings, data.get("previous"), _size(data["size"]) if "size" in data else None)
    elif command == "refresh":
        return jsonify(books=_batch_picks(_Home(), data, _ids(data.get("exclude", []))))
    elif command == "similar":
        home = _Home()
        key = data.get("id")
        if type(key) is not int or key not in home.books:
            abort(404)
        return jsonify(books=home.picks(key, _offset(data), _ids(data.get("exclude", []))))
    elif command in ("done", "expose", "dismiss", "reduce", "hide", "unhide"):
        keys = _ids(data.get("ids") if command == "expose" else [data.get("id")])
        if not keys or not keys.issubset(_visible()[0]):
            abort(404)
        if command == "done":
            key = keys.pop()
            if edit_book_read_status(key, read_status=True):
                abort(409)
        else:
            _signal(keys, command)
    else:
        abort(400)
    return jsonify(ok=True)
