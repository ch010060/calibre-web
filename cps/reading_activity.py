"""Private comic statistics. Keep observations separate from resume positions."""
import json
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from flask import abort
from sqlalchemy.exc import SQLAlchemyError

from . import calibre_db, db, home_history, ub


TAIPEI = timezone(timedelta(hours=8))
DAY_MS = 86_400_000


def preferences(user):
    saved = (getattr(user, "view_settings", None) or {}).get("reading_stats") or {}
    return dict(enabled=saved.get("enabled", True), guided=saved.get("guided", False))


def record(user_id, book_id, book_uuid, fmt, form):
    """Accept immutable batches out of order, including retries after a lost ACK."""
    now = time.time_ns() // 1_000_000
    try:
        visit, sequence, total = (int(form[key]) for key in ("visit", "sequence", "total"))
        device, mode = form["device"], form["mode"]
        raw = form["segments"]
        if len(raw) > 32768 or len(form.get("partial_ends", "")) > 512:
            abort(400)
        segments = json.loads(raw)
        partial = json.loads(form.get("partial_ends", "[]"))
    except (KeyError, ValueError, RecursionError):
        abort(422)
    if not (device in ("desktop", "phone", "tablet") and mode in ("single", "double", "strip")
            and 0 < visit <= now * 1000 + 999 and 0 < sequence <= 2147483647
            and 0 < total <= 2147483647 and isinstance(segments, list) and 1 <= len(segments) <= 100):
        abort(422)
    for segment in segments:
        if not isinstance(segment, list) or len(segment) != 3:
            abort(422)
        start, end, pages = segment
        if not (type(start) is int and type(end) is int and visit // 1000 <= start
                and 500 <= end - start <= 120000 and end <= now + 5000
                and isinstance(pages, list) and 1 <= len(pages) <= 32
                and all(type(p) is int and 1 <= p <= total for p in pages)):
            abort(422)
    # Indices of segments where the final image was visible but its bottom
    # wasn't reached. Older batches retain their original interpretation.
    if not isinstance(partial, list) or len(partial) > len(segments) or not all(
            type(i) is int and 0 <= i < len(segments) and total in segments[i][2] for i in partial):
        abort(422)
    # The route verifies the current archive revision. Bound observed pages
    # by the reader's image list, never an editable or stale Calibre column.
    values = dict(book_uuid=book_uuid, device=device, mode=mode, segments=segments,
                  total=total, revision=form["revision"], partial_ends=partial or None,
                  start_ms=min(s[0] for s in segments), end_ms=max(s[1] for s in segments))
    key = dict(user_id=user_id, book_id=book_id, format=fmt, visit=visit, sequence=sequence)
    model = ub.ReadingActivity
    try:
        statement = model.__table__.insert().prefix_with("OR IGNORE").values(**key, **values)
        if not ub.session.execute(statement).rowcount:
            prior = ub.session.query(model).filter_by(**key).one()
            if any(getattr(prior, k) != v for k, v in values.items()):
                ub.session.rollback()
                return "", 409
        ub.session.commit()
    except SQLAlchemyError:
        ub.session.rollback()
        return "", 503
    return "", 201


def _period(args):
    try:
        today = datetime.now(TAIPEI).date()
        last = date.fromisoformat(args.get("to", today.isoformat()))
        first = date.fromisoformat(args.get("from", (last - timedelta(days=29)).isoformat()))
    except (ValueError, OverflowError):
        abort(400)
    if not date(1970, 1, 1) <= first <= last <= today or (last - first).days >= 366:
        abort(400)
    return first, last


def _duration(intervals):
    """Union concurrent tabs/devices, including overlapping pages in a spread."""
    duration = sessions = previous = 0
    for start, end in sorted(intervals):
        if not previous or start - previous >= 1800000:
            sessions += 1
        duration += max(0, end - max(previous, start))
        previous = max(end, previous)
    return duration, sessions


def _bounds(first, last):
    lower = int(datetime.combine(first, datetime.min.time(), TAIPEI).timestamp()) * 1000
    return lower, lower + ((last - first).days + 1) * DAY_MS


def aggregate(rows, first, last, editions):
    # Half-open local days. A page on both sides of midnight is counted once
    # in the period, but appears on each day on which it was visible.
    lower, upper = _bounds(first, last)
    times, pages = defaultdict(list), defaultdict(set)
    for book_id, uuid, fmt, revision, segments in rows:
        if (book_id, uuid, fmt) not in editions:
            continue
        for start, end, numbers in segments:
            start, end = max(start, lower), min(end, upper)
            while start < end:
                day = (start - lower) // DAY_MS
                limit = min(end, lower + (day + 1) * DAY_MS)
                times[day].append((start, limit))
                pages[day].update((book_id, fmt, revision, number) for number in numbers)
                start = limit

    daily = []
    for day in sorted(times):
        duration, sessions = _duration(times[day])
        daily.append(dict(date=(first + timedelta(days=day)).isoformat(), active_ms=duration,
                          sessions=sessions, unique_pages=len(pages[day]),
                          books=len({page[0] for page in pages[day]})))
    unique = set().union(*pages.values())
    return dict(daily=daily, active_ms=sum(item["active_ms"] for item in daily),
                sessions=sum(item["sessions"] for item in daily), active_days=len(daily),
                unique_pages=len(unique), books=len({page[0] for page in unique}))


def summary(user_id, args, details=False):
    """Scope before aggregation, so a removed, archived or restricted book leaves no totals."""
    first, last = _period(args)
    formats = [f.upper() for f in home_history.FORMATS]
    catalog = (calibre_db.session.query(db.Books.id, db.Books.uuid, db.Data.format)
               .join(db.Data, db.Data.book == db.Books.id)
               .filter(calibre_db.common_filters(), db.Data.format.in_(formats)))
    editions = {(key, uuid, fmt.lower()) for key, uuid, fmt in catalog}
    visible = {key for key, _, _ in editions}
    lower, upper = _bounds(first, last)
    model = ub.ReadingActivity
    active = ub.session.query(model).filter(model.user_id == user_id, model.end_ms > lower, model.start_ms < upper)
    if details:
        from . import reading_insights
        result = reading_insights.report(user_id, active, first, last, editions, calibre_db)
    else:
        rows = active.with_entities(model.book_id, model.book_uuid, model.format, model.revision, model.segments)
        result = aggregate(rows.yield_per(250), first, last, editions)
    # Status is a current snapshot. Never backfill reading days from bookmarks or manual flags.
    completed = home_history.completed_ids(user_id)
    marked = visible.intersection(completed)
    dated = {key for key in marked if completed[key] is not None}
    history = ub.ComicHistory
    if marked - dated:
        # Some reader completions were timestamped before the status column existed.
        dated.update(key for key, in ub.session.query(history.book_id).filter(
            history.user_id == user_id, history.finished.is_(True), history.updated_at.isnot(None)))
    sources = Counter()
    if not home_history.config.config_read_column:
        for key, via in ub.session.query(ub.ReadBook.book_id, ub.ReadBook.completed_via).filter_by(
                user_id=user_id, read_status=ub.ReadBook.STATUS_FINISHED):
            if key in marked:
                sources[via or "unknown"] += 1
    elif marked:
        sources["shared"] = len(marked)
    result.update(period={"from": first.isoformat(), "to": last.isoformat(), "timezone": "Asia/Taipei"},
                  library=dict(books=len(visible), marked_read=len(marked), sources=dict(sources),
                               undated=len(marked - dated)))
    return result
