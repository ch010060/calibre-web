"""Personal comic shelves. Keep the shared metadata index free of account data."""
import os
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import islice

from flask import abort, jsonify, make_response, request, url_for
from flask_babel import gettext as _
from flask_login import current_user
from sqlalchemy import or_, text

from . import calibre_db, config, db, home_history, ub
from .helper import edit_book_read_status
from .home_ranking import Index, is_generic_author
from .render_template import render_title_template

_DEFAULTS = dict(reading=True, added=True, recent=False, suggested=True, favorite=False, later=False)


def _settings(value):
    if not isinstance(value, dict):
        return None
    order, enabled = value.get("order"), value.get("enabled")
    if not (isinstance(order, list) and all(isinstance(x, str) for x in order)
            and sorted(order) == sorted(_DEFAULTS) and isinstance(enabled, dict)
            and enabled.keys() == _DEFAULTS.keys() and all(type(v) is bool for v in enabled.values())
            and any(enabled.values()) and type(value.get("focus")) is bool
            and value.get("density") in ("compact", "standard", "large")):
        return None
    return dict(order=order, enabled=enabled, density=value["density"], focus=value["focus"])


def _stamp(path):
    try:
        info = os.stat(path)
        return info.st_ino, info.st_size, info.st_mtime_ns
    except FileNotFoundError:
        return None


@lru_cache(maxsize=1)
def _catalog(engine, stamp, wal):
    """Build once per library revision. No archive, image or per-book queries."""
    books = {}
    with engine.connect() as connection:
        for key, title, fmt in connection.execute(text(
                "SELECT b.id, b.title, d.format FROM books b JOIN data d ON b.id=d.book "
                "WHERE d.format IN ('CBZ','CBR','CBT') ORDER BY b.timestamp DESC,b.id DESC,d.format DESC")):
            if key not in books:
                books[key] = dict(title=title, formats=[], authors=[], publishers=[], tags=[], types=[],
                                  author_ids=[])
            books[key]["formats"].append(fmt.lower())
        for table, field, attr in (("authors", "author", "authors"), ("publishers", "publisher", "publishers"),
                                   ("tags", "tag", "tags"), ("series", "series", "types")):
            # All identifiers are fixed here, never taken from the request.
            sql = (f"SELECT l.book, a.id, a.name FROM books_{table}_link l "
                   f"JOIN {table} a ON l.{field}=a.id")
            for key, item_id, name in connection.execute(text(sql)):
                if key in books and name:
                    books[key][attr].append(name)
                    if attr == "authors" and not is_generic_author(name):
                        books[key]["author_ids"].append(item_id)
    return books, Index(books)


def _visible():
    path = os.path.join(config.config_calibre_dir, "metadata.db")
    books, ranking = _catalog(calibre_db.engine, _stamp(path), _stamp(path + "-wal"))
    # Reapply account limits and archive visibility even when the index is warm.
    visible = {row[0] for row in calibre_db.session.query(db.Books.id).filter(calibre_db.common_filters())}
    return {k: v for k, v in books.items() if k in visible}, ranking, books.keys() - visible


def _shelf_ids(visible):
    shelves = {"favorite": [], "later": []}
    aliases = {"我的最愛": "favorite", "favorites": "favorite", "favourites": "favorite",
               "想讀": "later", "want to read": "later", "read later": "later"}
    rows = (ub.session.query(ub.Shelf.name, ub.BookShelf.book_id)
            .join(ub.BookShelf, ub.BookShelf.shelf == ub.Shelf.id)
            .filter(or_(ub.Shelf.user_id == current_user.id, ub.Shelf.is_public == 1))
            .order_by(ub.BookShelf.date_added.desc()))
    for label, key in rows:
        name = aliases.get(label.strip().casefold())
        if name and key in visible and key not in shelves[name] and len(shelves[name]) < 12:
            shelves[name].append(key)
    return shelves


class _Home:
    def __init__(self):
        self.books, self.ranking, self.blocked = _visible()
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
        return dict(id=key, title=book["title"], author="、".join(book["authors"]).replace("|", ","),
                    publisher="、".join(book["publishers"]), type="、".join(book["types"]),
                    cover=url_for("web.get_cover", book_id=key, resolution="lg"),
                    gallery=url_for("web.show_book", book_id=key),
                    reader=url_for("web.read_book", book_id=key, book_format=fmt,
                                   p=1 if finished else page) if current_user.role_viewer() else None,
                    authorUrl=url_for("web.books_list", data="author", sort_param="stored",
                                      book_id=author[0]) if author else None,
                    page=page, total=row.get("total"), finished=finished, hidden=key in self.hidden,
                    when=date.isoformat() + "Z" if date else None, reason=reason)

    def shelves(self):
        enabled = self.settings["enabled"]
        recent = list(dict.fromkeys(row["book_id"] for row in self.rows))
        self.ids = _shelf_ids(self.books)
        self.ids["reading"] = [k for k in recent if k not in self.hidden and not self.latest[k]["finished"]
                               and self.latest[k]["page"]][:24]
        self.ids["recent"] = recent[:12]
        self.ids["added"] = list(islice(self.books, 8))
        for name, ids in self.ids.items():
            if enabled[name]:
                self.blocked.update(ids)
        return {name: [self.card(k) for k in ids] if enabled[name] else [] for name, ids in self.ids.items()}

    def picks(self, similar=None, offset=0, exclude=()):
        if not self.ids:
            self.shelves()
        if similar is not None:
            seeds = [similar]
        else:
            # A skim of just the cover should not train the next batch.
            ordered = [r["book_id"] for r in self.rows if r["when"] and r["book_id"] not in self.hidden and
                       (r["finished"] or (r["page"] or 0) > 1)]
            ordered.extend(k for k in self.ids["reading"] if self.latest[k]["page"] > 1)
            # Legacy status changes are a weak fallback, never displayed as reading dates.
            if len(set(ordered)) < 5:
                statuses = (ub.session.query(ub.ReadBook.book_id)
                            .filter_by(user_id=current_user.id, read_status=ub.ReadBook.STATUS_FINISHED)
                            .order_by(ub.ReadBook.last_modified.desc()))
                ordered.extend(k for k, in statuses if k in self.books and k not in self.hidden)
            ordered.extend(self.ids["favorite"])
            seeds = list(dict.fromkeys(ordered))[:5]
        now = datetime.utcnow()
        exposures = {k: max(0, s.impressions - (now - s.last_shown).days)
                     for k, s in self.signals.items() if s.last_shown}
        reduced = {k for k, s in self.signals.items() if s.reduced}
        picks = self.ranking.recommend(seeds, self.blocked.union(seeds, exclude), exposures=exposures,
                                       reduced=reduced, offset=offset, limit=6)
        return [self.card(key, reason=reason) for key, reason, score in picks if key in self.books]


def render(history=False):
    if current_user.is_anonymous:
        abort(403)
    home = _Home()
    if not home.books and not history:
        return None
    shelves = {} if history else home.shelves()
    if not history and home.settings["enabled"]["suggested"]:
        shelves["suggested"] = home.picks()
    payload = dict(view="history" if history else "home", homeUrl=url_for("web.index"),
                   booksUrl=url_for("web.books_list", data="newest", sort_param="stored"),
                   historyUrl=url_for("web.reading_history"), actionUrl=url_for("web.home_action"),
                   settings=home.settings, shelves=shelves,
                   history=[home.card(r["book_id"], r) for r in home.rows] if history else [])
    response = make_response(render_title_template("personal_home.html", payload=payload,
                             page="reading_history" if history else "personal_home",
                             title=_("Reading History") if history else _("Home")))
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _ids(value):
    if not isinstance(value, list) or len(value) > 60 or any(type(i) is not int for i in value):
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


def action():
    data = request.get_json(silent=True)
    if current_user.is_anonymous:
        abort(403)
    if not isinstance(data, dict):
        abort(400)
    command = data.get("action")
    if command == "settings":
        settings = _settings(data.get("settings"))
        if not settings:
            abort(400)
        current_user.set_view_property("personal_home", "layout", settings)
    elif command in ("refresh", "similar"):
        home = _Home()
        key = data.get("id") if command == "similar" else None
        if command == "similar" and (type(key) is not int or key not in home.books):
            abort(404)
        offset = data.get("offset", 0)
        if type(offset) is not int or not 0 <= offset <= 1000000:
            abort(400)
        return jsonify(books=home.picks(key, offset, _ids(data.get("exclude", []))))
    elif command in ("done", "expose", "dismiss", "reduce", "hide", "unhide"):
        keys = _ids(data.get("ids") if command == "expose" else [data.get("id")])
        if not keys or not keys.issubset(_visible()[0]):
            abort(404)
        if command == "done":
            key = keys.pop()
            if edit_book_read_status(key, read_status=True):
                abort(409)
            home_history.finish(current_user.id, key)
            ub.session.commit()
        else:
            _signal(keys, command)
    else:
        abort(400)
    return jsonify(ok=True)
