"""Account-scoped creator subscriptions. Only the intake worker publishes arrivals."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import secrets

from flask import abort, jsonify, request, make_response, url_for
from flask_login import current_user
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from . import calibre_db, config, creator_directory as directory, creator_identity, database_maintenance as dbm, db, ub


def _canonical(data, key):
    if key.startswith('a') and key not in data['profiles']:
        return data['original'].get(key[1:], key)
    return key


def _credits(data, book, uid):
    row = data['books'].get(str(book))
    if not uid or not row or row['uuid'] != uid:
        return set()
    keys = set(creator_identity.author_keys(book, uid, data))
    keys.update(k for k in row.get('circles', ()) if data['profiles'].get(k, {}).get('kind') == '社團')
    return keys


def _inventory(session, library, uuids):
    if len(set(uuids)) != len(uuids) or not all(uuids):
        raise ValueError('Invalid book identities')
    arrival = ub.LibraryArrival
    current = session.query(arrival.id, arrival.uuid, arrival.done, arrival.digest).filter_by(library=library)
    if len(uuids) <= 800:
        current = current.filter(arrival.uuid.in_(uuids))
    rows = {row.uuid: row for row in current.yield_per(128)}
    missing = [dict(library=library, uuid=uid) for uid in uuids if uid and uid not in rows]
    if missing:
        session.execute(arrival.__table__.insert(), missing)
        for row in current.filter(arrival.id > max((v.id for v in rows.values()), default=0)).yield_per(128):
            rows[row.uuid] = row
    return rows, len(missing)


def _deliver(session, library, pending, catalog):
    from . import app, lm

    follows = defaultdict(list)
    for row in session.query(ub.CreatorFollow).filter_by(library=library, mode='on'):
        follows[row.user_id].append(row)
    if not follows:
        return 0
    engine = create_engine('sqlite://', creator=lambda: dbm._connect(catalog), poolclass=NullPool)
    sent = 0
    with closing(Session(bind=engine)) as books:
        if books.query(db.Library_Id.uuid).all() != [(library,)]:
            raise dbm.MaintenanceError('library')
        for user in session.query(ub.User).filter(ub.User.id.in_(follows)):
            with app.test_request_context('/'):
                lm._update_request_context_with_user(user)
                if not user.role_viewer() or not directory.allowed():
                    continue
                data = directory.catalog()
                if not data:
                    raise ValueError('Creator directory unavailable')
                subscribed = defaultdict(list)
                for follow in follows[user.id]:
                    subscribed[_canonical(data, follow.key)].append(follow)
                archived = {i for i, in session.query(ub.ArchivedBook.book_id).filter_by(
                    user_id=user.id, is_archived=True)}
                visible = books.query(db.Books.id, db.Books.uuid).filter(calibre_db.common_filters(True))
                if len(pending) <= 800:
                    visible = visible.filter(db.Books.id.in_(pending.keys()))
                for book, uid in visible:
                    if book not in pending or book in archived or uid != pending[book].uuid:
                        continue
                    keys = _credits(data, book, uid)
                    reasons = sorted(f.key for k in keys & subscribed.keys() for f in subscribed[k]
                                     if f.since < pending[book].id)
                    if reasons:
                        session.add(ub.CreatorInbox(library=library, user_id=user.id, uuid=uid,
                                                    reasons=json.dumps(reasons)))
                        sent += 1
    return sent


def refresh(store, guard):
    """Commit first sight, decisions and notifications together. Never open book files."""
    library = store.library
    catalog = Path(config.config_calibre_dir).resolve() / 'metadata.db'
    if not library or library != config.config_calibre_uuid:
        raise dbm.MaintenanceError('library')
    with closing(Session(bind=ub.session.get_bind())) as session:
        guard()
        uuids = [b['uuid'] for b in store.books.values()]
        if len(set(uuids)) != len(uuids) or not all(uuids):
            raise ValueError('Invalid book identities')
        known_books = dict(session.connection().connection.execute(
            'SELECT uuid, digest FROM library_arrival WHERE library=? AND done=1', (library,)))
        changed = {i: b for i, b in store.books.items() if b['uuid'] not in known_books or
                   (not known_books[b['uuid']] and store.receipts[i].get('sha256'))}
        if not changed:
            return dict(added=0, updated=0, sent=0)
        session.execute(text('BEGIN IMMEDIATE'))
        rows, added = _inventory(session, library, [b['uuid'] for b in changed.values()])
        # Recheck content after taking the lock, including deleted books and concurrent arrivals.
        known = {d for d, in session.connection().connection.execute(
            'SELECT digest FROM library_arrival WHERE library=? AND digest IS NOT NULL', (library,))}
        pending, updates = {}, []
        for book, item in changed.items():
            row = rows[item['uuid']]
            receipt = store.receipts[book]
            digest = receipt.get('sha256')
            changes = dict(id=row.id)
            if digest and not row.digest:
                changes['digest'] = digest
            if not row.done:
                ready = receipt.get('processing', {}).get('creator') in ('ok', 'unsigned')
                valid = (item['fmt'] not in ('cbz', 'zip') or receipt.get('kind') == 'baseline'
                         or receipt.get('archive') == 'ok')
                if digest and not row.digest and digest in known:
                    changes['done'] = True
                elif ready and valid:
                    pending[book] = row
                    changes['done'] = True
            if digest:
                known.add(digest)
            if len(changes) > 1:
                updates.append(changes)
        sent = _deliver(session, library, pending, catalog) if pending else 0
        if updates:
            session.bulk_update_mappings(ub.LibraryArrival, updates)
        guard()
        session.commit()
        return dict(added=added, updated=len(updates), sent=sent)


def _state(data, key, group):
    mode = 'on' if any(r.mode == 'on' for r in group) else 'paused' if any(
        r.mode == 'paused' for r in group) else 'off'
    versions = sorted((r.key, r.revision) for r in group)
    members = sorted(data['profiles'][key].get('ids', ()))
    identity = (config.config_calibre_uuid, current_user.id, key, members, versions)
    return dict(key=key, mode=mode, revision=sha256(repr(identity).encode()).hexdigest())


def _change(session, data, key, group, payload):
    mode = payload.get('mode')
    if mode not in ('on', 'off', 'paused') or not isinstance(payload.get('revision'), str):
        abort(400)
    state = _state(data, key, group)
    if state['mode'] == mode:
        return state
    if state['revision'] != payload['revision'] or (mode == 'paused' and state['mode'] == 'off'):
        abort(409)
    library = config.config_calibre_uuid
    since = 0
    if mode == 'on':
        # Include books imported since the last daily run, even without a creator receipt.
        uuids = [uid for uid, in calibre_db.session.query(db.Books.uuid)]
        rows, _ = _inventory(session, library, uuids)
        since = max((r.id for r in rows.values()), default=0)
    active = [row for row in group if row.mode != 'off']
    if not active:
        row = next((r for r in group if r.key == key), None)
        if row is None:
            row = ub.CreatorFollow(library=library, user_id=current_user.id, key=key)
            session.add(row)
            group.append(row)
        row.followed_at = datetime.utcnow()
        row.cycle = since
        active.append(row)
    for row in active:
        # Keep an off revision so old devices cannot undo an unfollow with a stale first click.
        row.mode, row.since, row.revision = mode, since, secrets.token_hex(16)
    return _state(data, key, group)


def _feed(session, data, titles, groups, payload):
    library = config.config_calibre_uuid
    inbox, arrival = ub.CreatorInbox, ub.LibraryArrival
    entries = session.query(inbox, arrival.arrived_at, arrival.id).join(
        arrival, (inbox.uuid == arrival.uuid) & (inbox.library == arrival.library)
    ).filter(inbox.user_id == current_user.id, inbox.library == library).order_by(arrival.id.desc())
    books = {data['books'][str(i)]['uuid']: i for i in titles}
    items = []
    requested = set()
    if payload is not None:
        ids = payload.get('seen')
        if not isinstance(ids, list) or not 1 <= len(ids) <= 500 or not all(isinstance(i, str) for i in ids):
            abort(400)
        requested = set(ids)
    for row, arrived, arrival_id in entries:
        book = books.get(row.uuid)
        if book is None:
            continue
        reasons = {_canonical(data, key) for key in json.loads(row.reasons)
                   if any(f.key == key and f.mode != 'off' and f.cycle < arrival_id
                          for f in groups[_canonical(data, key)])}
        reasons &= _credits(data, book, row.uuid)
        if not reasons:
            continue
        if row.uuid in requested:
            requested.remove(row.uuid)
            row.seen = True
        items.append(dict(book=book, uuid=row.uuid, seen=row.seen, reasons=sorted(reasons),
                          day=(arrived + timedelta(hours=8)).date().isoformat(), arrived=arrived.isoformat() + 'Z'))
    if requested:
        abort(404)
    return dict(items=items, unseen=sum(not item['seen'] for item in items))


def _groups(session, data):
    groups = defaultdict(list)
    for row in session.query(ub.CreatorFollow).filter_by(library=config.config_calibre_uuid,
                                                        user_id=current_user.id):
        groups[_canonical(data, row.key)].append(row)
    return groups


def home_arrivals(books):
    if not directory.allowed() or not current_user.role_viewer() or not config.config_calibre_uuid:
        return []
    if not ub.session.query(ub.CreatorInbox.uuid).filter_by(
            library=config.config_calibre_uuid, user_id=current_user.id, seen=False).first():
        return []
    data = directory.catalog()
    if not data:
        return []
    visible = [i for i, b in books.items() if data['books'].get(str(i), {}).get('uuid') == b['uuid']]
    feed = _feed(ub.session, data, visible, _groups(ub.session, data), None)
    return [item['book'] for item in feed['items'] if not item['seen']]


def _center(result, data, titles, groups):
    from . import personal_shelves
    from .render_template import render_title_template

    uid = current_user.id
    shelves = personal_shelves.ids(uid, titles)
    favorites, later = set(shelves['favorite']), set(shelves['later'])
    read = {i for i, in ub.session.query(ub.ReadBook.book_id).filter_by(
        user_id=uid, read_status=ub.ReadBook.STATUS_FINISHED)}
    dates = {i: date.isoformat() if date else '' for i, date in calibre_db.session.query(
        db.Books.id, db.Books.timestamp) if i in titles}
    unseen = defaultdict(int)

    def work(i):
        return dict(book=i, title=titles[i], href=url_for('web.show_book', book_id=i),
                    cover=url_for('web.get_cover', book_id=i, resolution='lg'))

    for item in result['items']:
        i = item['book']
        item.update(work(i), favorite=i in favorites, later=i in later,
                    author='、'.join(data['profiles'][k]['name'] for k in item['reasons']))
        if not item['seen']:
            for k in item['reasons']:
                unseen[k] += 1

    def profile(key):
        p = data['profiles'][key]
        ids = sorted((i for i in p['books'] if i in titles and
                      key in _credits(data, i, data['books'][str(i)]['uuid'])),
                     key=lambda i: (dates.get(i, ''), i), reverse=True)
        return dict(key=key, name=p['name'], kind=p['kind'], aliases=p.get('aliases', []),
                    href=url_for('web.creator_directory', who=key), count=len(ids),
                    image=url_for('web.creator_portrait', key=key) if p.get('image') else '',
                    background='', unread=len(set(ids) - read), unseen=unseen[key],
                    works=[work(i) for i in ids[:3]], latest=dates.get(ids[0], '') if ids else '')

    for row in result['follows']:
        key = row['key']
        row.update(profile(key), followed=min(f.followed_at for f in groups[key]
                                              if f.mode != 'off').isoformat() + 'Z')
    result['follows'].sort(key=lambda row: row['followed'], reverse=True)
    # Resolve the hero art first. Keep sidecar lookups bounded on large shelves.
    people = {r['key']: r for r in result['follows']}
    priority = dict.fromkeys(k for item in result['items'] for k in item['reasons'])
    priority.update(people)
    for key in list(priority)[:12]:
        p = data['profiles'][key]
        token = directory.backdrop(data, key, p, titles)
        if token:
            people[key]['background'] = url_for('web.creator_banner', key=key, variant='background-desktop', v=token)
        elif p.get('banner') and p.get('background') != 'hidden' and not p.get('skip_banner'):
            people[key]['background'] = url_for('web.creator_banner', key=key)
    suggestions = {}
    for i in shelves['favorite']:
        for k in sorted(_credits(data, i, data['books'][str(i)]['uuid'])):
            if k not in groups and k not in suggestions and len(suggestions) < 6:
                suggestions[k] = dict(profile(k), reason=titles[i], mode='off', followed='')
        if len(suggestions) == 6:
            break
    result.update(suggestions=list(suggestions.values()), account=uid, endpoint=url_for('web.followed_creators'))
    return make_response(render_title_template('creator_follows.html', payload=result, title='收藏作者',
                                               page='creator_follows', collection_nav='creators'))


def response(center=False):
    if not directory.allowed() or not current_user.role_viewer():
        abort(403)
    if 'account' in request.args and request.args['account'] != str(current_user.id):
        abort(409)
    library = config.config_calibre_uuid
    if not library or calibre_db.session.query(db.Library_Id.uuid).all() != [(library,)]:
        abort(409)
    payload = request.get_json(silent=True) if request.method == 'POST' else None
    if request.method == 'POST' and (not isinstance(payload, dict) or
                                     set(payload) not in ({'key', 'mode', 'revision'}, {'seen'})):
        abort(400)
    key = payload.get('key') if payload else None if center else request.args.get('key')
    batch = not center and not payload and 'keys' in request.args
    if key is not None and (not isinstance(key, str) or not key or len(key) > 100):
        abort(400)
    with closing(Session(bind=ub.session.get_bind())) as session:
        if payload:
            session.execute(text('BEGIN IMMEDIATE'))
        data = directory.catalog()
        if not data:
            abort(503)
        groups = _groups(session, data)
        if batch:
            keys = request.args['keys'].split(',')
            if len(keys) > 100 or any(not k or len(k) > 100 for k in keys):
                abort(400)
            mapping = {k: _canonical(data, k) for k in keys}
            scope = {i for k in set(mapping.values()) for i in data['profiles'].get(k, {}).get('books', ())}
            titles = directory.visible(data, scope)
            available = {k for i in titles for k in _credits(data, i, data['books'][str(i)]['uuid'])}
            result = {k: _state(data, target, groups[target]) for k, target in mapping.items() if target in available}
        elif key is not None:
            key = _canonical(data, key)
            profile = data['profiles'].get(key)
            if not profile or not any(key in _credits(data, i, data['books'][str(i)]['uuid'])
                                      for i in directory.visible(data, profile['books'])):
                abort(404)
            result = (_change(session, data, key, groups[key], payload) if payload
                      else _state(data, key, groups[key]))
        else:
            scope = {i for k in groups for i in data['profiles'].get(k, {}).get('books', ())}
            titles = directory.visible(data, None if center else scope)
            available = {k for i in titles for k in _credits(data, i, data['books'][str(i)]['uuid'])}
            result = _feed(session, data, titles, groups, payload)
            result['follows'] = [_state(data, k, rows) for k, rows in groups.items()
                                 if k in available and any(r.mode != 'off' for r in rows)]
            result['sync'] = sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
            if center:
                reply = _center(result, data, titles, groups)
        if payload:
            session.commit()
    if not center:
        reply = jsonify(result)
    reply.headers['Cache-Control'] = 'private, no-store'
    return reply
