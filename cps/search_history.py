"""Account-local search history. No query is inferred from browsing or suggestion traffic."""
from datetime import datetime
from hashlib import sha256
import json
import time

from flask import abort, request, session
from flask_login import current_user

from . import logger, ub

log = logger.create()
_LIMIT = 50
_PENDING = 'search_submission'


def _digest(term, mode):
    return sha256(f"{current_user.id}:{mode}:{term}".encode()).hexdigest()


def submit(term, mode):
    # Only a CSRF-checked POST creates a short-lived intent for the canonical
    # results URL. Keep the query itself out of the session cookie.
    if current_user.is_authenticated and not current_user.is_anonymous and 0 < len(term) <= 1024:
        session[_PENDING] = [_digest(term, mode), time.time()]


def consume(term, mode, offset):
    if _PENDING not in session:
        return False
    digest, created = session.pop(_PENDING)
    return (not offset and 0 <= time.time() - created < 60
            and current_user.is_authenticated and not current_user.is_anonymous
            and digest == _digest(term, mode))


def _preferences(connection, uid):
    prefs = ub.SearchPreference.__table__
    row = connection.execute(prefs.select().where(prefs.c.user_id == uid)).first()
    return dict(enabled=row.enabled, previews=row.previews) if row else dict(enabled=True, previews=True)


def _ensure_preference(connection, uid):
    # Take SQLite's write lock before reading the preference and trimming.
    prefs = ub.SearchPreference.__table__
    connection.execute(prefs.insert().prefix_with('OR IGNORE').values(user_id=uid))


def advanced_criteria(item_id):
    """Replay the owner's criteria, never the label or a short-lived paging token."""
    if not current_user.is_authenticated or current_user.is_anonymous:
        abort(403)
    if not item_id or len(item_id) > 19 or not item_id.isdecimal() or int(item_id) >= 2**63:
        abort(404)
    uid = int(current_user.id)
    history = ub.SearchHistory.__table__
    with ub.session.get_bind().connect() as connection:
        if not _preferences(connection, uid)['enabled']:
            abort(404)
        row = connection.execute(history.select().where(
            (history.c.user_id == uid) & (history.c.id == int(item_id))
            & (history.c.mode == 'advanced'))).first()
        if row is None:
            abort(404)
        return json.loads(row.query)


def record(term, mode, count, entries, summary=None):
    """Commit only after successful rendering, separately from the library session."""
    try:
        uid = int(current_user.id)
        history = ub.SearchHistory.__table__
        own = history.c.user_id == uid
        with ub.session.get_bind().begin() as connection:
            _ensure_preference(connection, uid)
            prefs = _preferences(connection, uid)
            if not prefs['enabled']:
                return
            refs = [[entry.Books.id, entry.Books.uuid] for entry in entries[:3]] if prefs['previews'] else []
            if mode == 'advanced':
                # A stable key for equivalent selections. Keep the human-readable
                # summary alongside the preview so listing history needs no library queries.
                criteria = {k: sorted(v) if isinstance(v, list) else v for k, v in term.items()}
                term = json.dumps(criteria, sort_keys=True, ensure_ascii=False)
                refs = dict(summary=summary, books=refs)
            values = dict(last_used_at=datetime.utcnow(), result_count=count, preview=refs)
            match = own & (history.c.mode == mode) & (history.c.query == term)
            if not connection.execute(history.update().where(match).values(**values)).rowcount:
                connection.execute(history.insert().values(user_id=uid, mode=mode, query=term, **values))
            stale = connection.execute(_recent(history, own).offset(_LIMIT)).fetchall()
            if stale:
                connection.execute(history.delete().where(own & history.c.id.in_([r.id for r in stale])))
    except Exception:
        # SQL errors may contain the full query in their parameters.
        log.warning("Search history could not be saved")


def _recent(history, own):
    return history.select().where(own).order_by(history.c.last_used_at.desc(), history.c.id.desc())


def manage(item_id=None):
    uid = int(current_user.id)
    history = ub.SearchHistory.__table__
    own = history.c.user_id == uid
    with ub.session.get_bind().begin() as connection:
        if request.method == 'DELETE':
            target = own if item_id is None else own & (history.c.id == item_id)
            connection.execute(history.delete().where(target))
        elif request.method == 'POST':
            data = request.get_json(silent=True)
            if (not isinstance(data, dict) or not data or set(data) - {'enabled', 'previews'}
                    or not all(isinstance(v, bool) for v in data.values())):
                abort(400)
            _ensure_preference(connection, uid)
            prefs = ub.SearchPreference.__table__
            connection.execute(prefs.update().where(prefs.c.user_id == uid).values(**data))
        state = _preferences(connection, uid)
        state['items'] = []
        if state['enabled']:
            rows = connection.execute(_recent(history, own).limit(_LIMIT))
            state['items'] = [dict(id=r.id, mode=r.mode, count=r.result_count,
                                   query=r.preview['summary'] if r.mode == 'advanced' else r.query)
                              for r in rows]
        return state


def preview_refs(item_id):
    uid = int(current_user.id)
    history = ub.SearchHistory.__table__
    with ub.session.get_bind().connect() as connection:
        prefs = _preferences(connection, uid)
        if not prefs['enabled'] or not prefs['previews']:
            abort(404)
        row = connection.execute(history.select().where(
            (history.c.user_id == uid) & (history.c.id == item_id))).first()
        if row is None:
            abort(404)
        refs = row.preview['books'] if row.mode == 'advanced' else row.preview
        return refs[:3]
