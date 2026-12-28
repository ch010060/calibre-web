"""Publish one library's offline comic recommendations under the shared intake lock."""
from contextlib import closing
from hashlib import sha256
import logging
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic

from scripts import intake_status, maintenance_events
from .. import config, database_maintenance as dbm, meili_sync, ub


def snapshot_path(settings=None):
    """Path only. Never open a connection or queue work on a reader request."""
    library = getattr(settings or config, 'config_calibre_uuid', None)
    if library and ub.app_DB_path:
        return intake_status.gallery_path(ub.app_DB_path, library)


def _scopes(books, app_db, catalog):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool
    from scripts.discovery_input import user_scope
    from .. import app, calibre_db, db, lm

    # Login signals persist browser sessions. Bind just the request-local principal
    # and use private worker sessions, including for the archive visibility check.
    def reader(path):
        engine = create_engine('sqlite://', creator=lambda: dbm._connect(path), poolclass=NullPool)
        return closing(Session(bind=engine))

    scopes = {}
    with reader(app_db) as users, reader(catalog) as library:
        for user in users.query(ub.User).order_by(ub.User.id):
            if user.is_anonymous or not user.is_authenticated or not user.role_viewer():
                continue
            with app.test_request_context('/'):
                lm._update_request_context_with_user(user)
                archived = {i for i, in users.query(ub.ArchivedBook.book_id).filter_by(
                    user_id=user.id, is_archived=True)}
                query = library.query(db.Books.id, db.Books.uuid).filter(
                    calibre_db.common_filters(allow_show_archived=True))
                visible = {i: books[i] for i, uid in query
                           if i not in archived and i in books and books[i]['uuid'] == uid}
                allowed, hidden, blocked = user_scope(visible, app_session=users, library_session=library)
                scopes[user.id] = (sorted(allowed.keys() - blocked), sorted(hidden))
    return scopes


def _vectors(index, books, documents, target, guard):
    """Meili has no book UUID field. Bind through the exact local document in this catalog revision."""
    import numpy as np

    vectors = {}
    stats = index.request('GET', index.prefix + '/stats')
    if stats['isIndexing'] or stats['numberOfDocuments'] != len(documents):
        raise dbm.MaintenanceError('index')
    for offset in range(0, len(documents), 128):
        guard()
        page = index.request('GET', index.prefix + '/documents',
                             params=dict(offset=offset, limit=128, retrieveVectors='true'))
        if page['offset'] != offset or page['total'] != len(documents):
            raise dbm.MaintenanceError('changed')
        for doc in page['results']:
            key = doc['id']
            if key not in books:
                continue
            data = doc.pop('_vectors')[target]['embeddings']
            if (key in vectors or len(data) != 1 or not books[key]['uuid']
                    or meili_sync._document_digest(doc) != meili_sync._document_digest(documents[key])):
                raise dbm.MaintenanceError('index')
            vectors[key] = np.asarray(data[0], dtype=np.float32)
    if vectors.keys() != books.keys():
        raise dbm.MaintenanceError('index')
    return vectors


def _checksum(db):
    # SQLite's quick_check cannot detect an intact row with damaged JSON.
    digest = sha256()
    for query in ("SELECT scope,CAST(book AS TEXT),uuid,data,state FROM picks ORDER BY scope,book",
                  "SELECT scope,CAST(book AS TEXT),CAST(part AS TEXT),data FROM pick_pages ORDER BY scope,book,part"):
        for row in db.execute(query):
            digest.update("\0".join(row).encode("utf-8"))
            digest.update(b"\0")
    return digest.hexdigest()


def _previous(path):
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError('Invalid discovery path')
    if path.is_file():
        try:
            with closing(dbm._connect(path)) as db:
                if db.execute('PRAGMA quick_check').fetchone() != ('ok',):
                    return None
                stamp, rows, pages, checksum = db.execute('SELECT stamp,rows,pages,checksum FROM revision').fetchone()
                if (rows == db.execute('SELECT count(*) FROM picks').fetchone()[0]
                        and pages == db.execute('SELECT count(*) FROM pick_pages').fetchone()[0]
                        and checksum == _checksum(db)):
                    return stamp
        except (sqlite3.DatabaseError, TypeError):
            return None


def _build(path, books, scopes, vectors, stamp, guard):
    from scripts.discovery_cache import refresh

    stats = dict(accounts=len(scopes), vectors=len(vectors), ranked=0, neighbors=0, written=0, removed=0)
    live = set()
    for account, (ids, hidden) in scopes.items():
        subset = {k: books[k] for k in ids}
        for include in (True, False):
            guard()
            row = refresh(path, account, subset, vectors, hidden_tags=hidden, include_ai=include, guard=guard)
            live.add(row['scope'])
            for name in ('ranked', 'neighbors', 'written', 'removed'):
                stats[name] += row[name]
    with closing(sqlite3.connect(path)) as db, db:
        for scope, in db.execute('SELECT DISTINCT scope FROM picks').fetchall():
            if scope not in live:
                db.execute('DELETE FROM pick_pages WHERE scope=?', (scope,))
                stats['removed'] += db.execute('DELETE FROM picks WHERE scope=?', (scope,)).rowcount
        db.execute('CREATE TABLE IF NOT EXISTS revision(stamp TEXT, rows INTEGER, pages INTEGER, checksum TEXT)')
        db.execute('DELETE FROM revision')
        db.execute('INSERT INTO revision SELECT ?, (SELECT count(*) FROM picks), (SELECT count(*) FROM pick_pages), ?',
                   (stamp, _checksum(db)))
    return stats


def _publish(settings, guard):
    from scripts import discovery_rank
    from scripts.discovery_input import load_books
    from .. import creator_directory

    path = snapshot_path(settings)
    library = settings.config_calibre_uuid
    app = Path(ub.app_DB_path).resolve()
    catalog = (Path(settings.config_calibre_dir) / 'metadata.db').resolve(strict=True)
    source = dbm._catalog_stamp(catalog)
    index = meili_sync._Index()
    target = meili_sync._vector_target()
    checked = 0

    def check():
        nonlocal checked
        if guard:
            guard()
        if (snapshot_path(settings) != path or settings.schedule_daily_paused
                or not settings.schedule_auto_maintenance or settings.config_use_google_drive
                or source != dbm._catalog_stamp(catalog) or intake_status.foreground()):
            raise InterruptedError
        if monotonic() >= checked:
            if maintenance_events.pause_reason(app, library):
                raise InterruptedError
            checked = monotonic() + 1

    check()
    with closing(dbm._connect(app)) as db:
        db.execute('ATTACH DATABASE ? AS catalog', (catalog.as_uri() + '?mode=ro',))
        dbm._identity(db, catalog, library)
    creators = creator_directory.location()
    if not creators.is_file():
        return dict(skipped=True)
    edits = creator_directory.sidecar('edits')
    books = load_books(catalog, app, creators, edits)
    scopes = _scopes(books, app, catalog)
    identity = index.identity()
    if not identity:
        raise dbm.MaintenanceError('index')
    stamp = meili_sync._digest([library, discovery_rank._VERSION, identity, target, books, scopes,
                                sha256(Path(discovery_rank.__file__).with_name('discovery_origins.json')
                                       .read_bytes()).hexdigest()])
    previous = _previous(path)
    check()
    if previous == stamp:
        return dict(accounts=len(scopes), vectors=0, written=0, removed=0, ranked=0, neighbors=0)
    if not scopes and not previous:
        return dict(accounts=0, skipped=True)
    intake_status.queue_gallery(app, library)
    with closing(dbm._connect(catalog)) as db:
        documents = meili_sync._documents(db, 'main')
    vectors = _vectors(index, books, documents, target, check) if scopes else {}
    # Never expose a partially refreshed account or an older scope on failure.
    with TemporaryDirectory(dir=path.parent, prefix='.gallery-') as folder:
        temp = Path(folder) / 'pending.db'
        if previous:
            shutil.copyfile(path, temp)
        stats = _build(temp, books, scopes, vectors, stamp, check)
        if (_previous(temp) != stamp or index.identity() != identity or _scopes(books, app, catalog) != scopes
                or meili_sync._vector_target() != target or load_books(catalog, app, creators, edits) != books):
            raise dbm.MaintenanceError('changed')
        check()
        temp.chmod(0o600)
        os.replace(temp, path)
    return stats


def refresh_gallery(settings, *, guard=None):
    """The daily task already holds worker_lock. Direct calls acquire it here."""
    if (not snapshot_path(settings) or not getattr(settings, 'schedule_auto_maintenance', False)
            or not meili_sync.meili.is_enabled() or not meili_sync._vector_target()):
        return dict(skipped=True)
    if guard is None:
        with intake_status.worker_lock(ub.app_DB_path):
            return refresh_gallery(settings, guard=lambda: None)
    app, library = ub.app_DB_path, settings.config_calibre_uuid
    pending = intake_status.gallery_path(app, library).with_suffix('.pending')
    try:
        stats = _publish(settings, guard)
    except InterruptedError:
        intake_status.queue_gallery(app, library)
        return dict(deferred=1)
    except Exception:
        intake_status.queue_gallery(app, library)
        raise
    if pending.exists():
        intake_status.queue_gallery(app, library).unlink()
    return stats


def resume_gallery():
    """The separate tag interpreter hands off only committed changes; an idle tick is a stat."""
    path = snapshot_path()
    if not path or not path.with_suffix('.pending').is_file():
        return
    try:
        with intake_status.worker_lock(ub.app_DB_path):
            if snapshot_path() == path and path.with_suffix('.pending').is_file():
                result = refresh_gallery(config, guard=lambda: None)
                logging.getLogger(__name__).info('Gallery discovery: %s', result)
    except BlockingIOError:
        return
    except Exception as exc:
        logging.getLogger(__name__).warning('Gallery discovery deferred: %s', type(exc).__name__)
