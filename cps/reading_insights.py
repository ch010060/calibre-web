"""On-demand comic reading insights. Never loaded by the reader or search."""
from collections import Counter, defaultdict
from datetime import timedelta

from flask import url_for
from sqlalchemy.orm import selectinload

from . import db, ub
from .reading_activity import DAY_MS, _bounds, _duration

HOUR = 3600000
BREAK = HOUR // 2
DEVICES = {"phone": "手機", "tablet": "平板", "desktop": "電腦"}
MODES = {"single": "單頁", "double": "雙頁", "strip": "長條"}
LENGTHS = ((16, "1–16 頁"), (32, "17–32 頁"), (64, "33–64 頁"), (96, "65–96 頁"),
           (159, "97–159 頁"), (float("inf"), "160 頁以上"))


def comic_type(tags):
    if "其他:畫集" in tags:
        return "同人畫集" if "分類:同人誌" in tags else "其他畫集"
    if "其他:總集篇" in tags:
        return "總集篇"
    if "其他:單行本" in tags:
        return "漫畫單行本"
    return "同人誌" if "分類:同人誌" in tags else "CG 及其他"


class Cycle:
    """Keep coverage across sessions, separately per actual archive version."""

    def __init__(self):
        self.seen = set()
        self.finished = 0
        self.at_end = False

    def observe(self, pages, total):
        if not total or not pages:
            return False
        if self.at_end:
            # Lingering on the end or flicking back a page is not a second read.
            if min(pages) > max(1, total // 5):
                return False
            self.seen.clear()
            self.at_end = False
        self.seen.update(pages)
        if total in pages and len(self.seen) * 5 >= total * 4:
            self.finished += 1
            self.at_end = True
            return True
        return False


class Metrics:
    def __init__(self):
        self.active_ms = self.views = self.completions = self.rereads = self.revisits = 0
        self.pages = set()

    def as_dict(self):
        return dict(active_ms=self.active_ms, views=self.views, unique_pages=len(self.pages),
                    completions=self.completions, rereads=self.rereads, revisits=self.revisits)


class Breakdown:
    def __init__(self):
        self.times = Counter()
        self.views = Counter()
        self.books = defaultdict(set)

    def add(self, name, book, active_ms, views):
        self.books[name].add(book)
        self.times[name] += active_ms
        self.views[name] += views

    def items(self, limit=None):
        return [dict(name=name, active_ms=ms, views=self.views[name], books=len(self.books[name]))
                for name, ms in self.times.most_common(limit)]


def measure(events, first, last):
    """Merge overlapping reports before counting time and individual page appearances."""
    lower, upper = _bounds(first, last)
    cycles = defaultdict(Cycle)
    last_book, page_end, visit_end, lengths = {}, {}, {}, {}
    works, daily = defaultdict(Metrics), defaultdict(lambda: defaultdict(Metrics))
    intervals = defaultdict(list)
    devices, modes, hours = Breakdown(), Breakdown(), Breakdown()
    page_views = Counter()
    busy_until = lower
    for start, end, book, fmt, revision, total, device, mode, visit, numbers, *partial in sorted(events):
        if start >= upper:
            break
        # A flush overlaps the next by 500 ms. Concurrent readers can see
        # the same page too. A return after it left the screen is a new view.
        new, arrivals = set(), set()
        images = [(book, fmt, revision, page) for page in numbers]
        for key in images:
            previous = page_end.get(key, 0)
            if previous < start:
                new.add(key[-1])
            page_end[key] = max(end, previous)
            # Still count time and page views. Leave the finish eligible for
            # a later, possibly overlapping flush once the bottom is reached.
            if key[-1] == total and partial and partial[0]:
                continue
            # A stationary tab must not hide a page turn in a different visit.
            # Within a visit, overlapping flushes describe the same dwell.
            prior = visit_end.get((visit, key), 0)
            if prior < start:
                arrivals.add(key[-1])
            visit_end[visit, key] = max(end, prior)
        revisit = book in last_book and start - last_book[book] >= BREAK
        last_book[book] = max(end, last_book.get(book, 0))
        cycle = cycles[book, fmt, revision, total]
        # A single image or spread shown concurrently is still one read.
        duplicate = cycle.at_end and total in arrivals and not new
        completed = not duplicate and cycle.observe(arrivals, total)
        if end <= lower:
            continue
        if total:
            lengths[book] = total
        work = works[book]
        work.pages.update(images)
        # Attribute view and completion events to the day they began. A page
        # visible across midnight contributes time and coverage to both days.
        if start >= lower:
            for item in (work, daily[(start - lower) // DAY_MS][book]):
                item.views += len(new)
                item.completions += int(completed)
                item.rereads += int(completed and cycle.finished > 1)
                item.revisits += int(revisit)
            page_views.update((book, fmt, revision, p) for p in new)
        views = len(new) if start >= lower else 0
        # Earlier foreground intervals own the shared time; deterministic ties
        # keep device, mode and work totals equal to the global interval union.
        ms = max(0, min(end, upper) - max(start, busy_until))
        devices.add(DEVICES[device], book, ms, views)
        modes.add(MODES[mode], book, ms, views)
        work.active_ms += ms
        cursor, end = max(start, lower), min(end, upper)
        while cursor < end:
            hour = (cursor - lower) // HOUR
            stop = min(end, lower + (hour + 1) * HOUR)
            day = hour // 24
            intervals[day].append((cursor, stop))
            item = daily[day][book]
            item.pages.update(images)
            part = max(0, stop - max(cursor, busy_until))
            item.active_ms += part
            hours.add("%02d" % (hour % 24), book, part, views)
            views = 0
            cursor = stop
        busy_until = max(busy_until, end)

    def summarize(group):
        totals = {key: sum(getattr(w, key) for w in group.values()) for key in (
            "active_ms", "views", "completions", "rereads", "revisits")}
        return dict(totals, books=len(group), unique_pages=sum(len(w.pages) for w in group.values()))

    def entries(group):
        return [dict(w.as_dict(), id=key) for key, w in group.items()]

    days = [dict(summarize(group), date=(first + timedelta(days=d)).isoformat(),
                 sessions=_duration(intervals[d])[1], works=entries(group)) for d, group in sorted(daily.items())]
    result = dict(summarize(works), daily=days, active_days=len(days), sessions=sum(d["sessions"] for d in days),
                  devices=devices.items(), modes=modes.items(), hours=hours.items(), works=entries(works))
    return result, lengths, page_views


def _metadata(library, ids):
    books = {}
    query = library.session.query(db.Books).options(
        selectinload(db.Books.authors), selectinload(db.Books.tags), selectinload(db.Books.languages),
        selectinload(db.Books.data))
    for start in range(0, len(ids), 400):
        for book in query.filter(db.Books.id.in_(ids[start:start + 400])):
            books[book.id] = book
    return books


def report(user_id, active, first, last, editions, library):
    from . import isoLanguages, page_favorites
    model = ub.ReadingActivity
    _, upper = _bounds(first, last)
    # Only fetch prior coverage for books in this window. No archive reads,
    # no write-side counters that can diverge after offline retries or removals.
    rows = (ub.session.query(model.book_id, model.book_uuid, model.format, model.revision, model.total,
                             model.device, model.mode, model.visit, model.segments, model.partial_ends)
            .filter(model.user_id == user_id, model.start_ms < upper,
                    model.book_id.in_(active.with_entities(model.book_id))).yield_per(250))
    events = ((start, end, book, fmt, rev or "", total or 0, device, mode, visit, pages, i in (partial or ()))
              for book, uuid, fmt, rev, total, device, mode, visit, segments, partial in rows
              if (book, uuid, fmt) in editions for i, (start, end, pages) in enumerate(segments))
    result, lengths, views = measure(events, first, last)
    saved = ub.PageFavorite
    favorites = [f for f in ub.session.query(saved).filter_by(user_id=user_id).order_by(saved.created_at.desc())
                 if (f.book_id, f.book_uuid, f.format) in editions]
    books = _metadata(library, list({w["id"] for w in result["works"]} | {f.book_id for f in favorites}))
    languages = dict(isoLanguages.get_language_names("zh_Hant_TW") or {}, jpn="日文", zho="中文", eng="英文")
    groups = {key: Breakdown() for key in ("types", "lengths", "authors", "tags", "languages")}
    for work in result["works"]:
        key = work["id"]
        book = books[key]
        work.update(title=book.title, url=url_for("web.show_book", book_id=key),
                    cover=url_for("web.get_cover", book_id=key))
        total = lengths.get(key)
        length = next(label for n, label in LENGTHS if total <= n) if total else "未知"
        tags = [tag.name for tag in book.tags]
        values = dict(types=[comic_type(tags)], lengths=[length], tags=tags,
                      authors=[a.name.replace("|", ",") for a in book.authors],
                      languages=[languages.get(lang.lang_code, lang.lang_code)
                                 for lang in book.languages] or ["未設定"])
        for field, labels in values.items():
            for label in labels:
                groups[field].add(label, key, work["active_ms"], work["views"])
    for field, breakdown in groups.items():
        result[field] = breakdown.items(10 if field in ("authors", "tags", "languages") else None)
    # A changed archive can have a different page at the same offset. Leave
    # resolving such favorites to the dedicated gallery.
    saved_views = Counter()
    versions = {}
    for f in favorites:
        from . import web
        book = books[f.book_id]
        key = (f.book_id, f.format)
        if key not in versions:
            versions[key] = (page_favorites.revision(book, f.format),
                             web.archive_version(web._comic_archive_path(book, f.format)))
        current, archive = versions[key]
        if f.revision and f.revision == current:
            saved_views[f.id] = views[f.book_id, f.format, archive, f.page]
    result["favorites"] = []
    for f in sorted(favorites, key=lambda f: -saved_views[f.id]):
        book = books[f.book_id]
        if f.id not in saved_views:
            continue
        result["favorites"].append(dict(title=book.title, page=f.page,
                                        views=saved_views[f.id],
                                        url=url_for("web.read_book", book_id=book.id, book_format=f.format,
                                                    favorite=f.id, source="favorites"),
                                        cover=url_for("web.get_cover", book_id=book.id)))
        if len(result["favorites"]) >= 6:
            break
    return result
