"""Optional local discovery. Never apply an identity match or replace a portrait here."""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from .creator_banners import read_only
from .creator_discovery import OCR_TIMEOUT, discover
from .creator_pixiv import _protected
from .creator_registration import register
from .creator_sources import refresh_sources


def ignore_pair(state, left, right, ignored=True):
    if left == right or not all(re.fullmatch(r'a[1-9][0-9]*', key) for key in (left, right)):
        raise ValueError('Two distinct author keys required')
    pair = tuple(sorted((left, right)))
    with closing(sqlite3.connect(state, timeout=1)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS ignored_pairs(left_key TEXT,right_key TEXT,'
                   'PRIMARY KEY(left_key,right_key))')
        if ignored:
            db.execute('INSERT OR IGNORE INTO ignored_pairs VALUES (?,?)', pair)
            db.execute("DELETE FROM discovery_candidates WHERE kind='merge' AND min(key,value)=? "
                       "AND max(key,value)=?", pair)
        else:
            db.execute('DELETE FROM ignored_pairs WHERE left_key=? AND right_key=?', pair)


def merge_counts(state, edits):
    protected = _protected(edits)
    with read_only(state) as db:
        pairs = db.execute("SELECT DISTINCT min(key,value),max(key,value) FROM discovery_candidates "
                           "WHERE kind='merge'").fetchall()
    return dict(pairs=len(pairs), manual=sum(bool(protected.intersection(pair)) for pair in pairs))


def recycle(catalog, state, now, guard):
    """After 30 days out of use, move unlinked originals to recoverable storage."""
    with closing(sqlite3.connect(catalog.as_uri() + '?mode=rw', uri=True, timeout=1)) as db, db:
        db.execute('ATTACH DATABASE ? AS audit', (str(state),))
        # Multi-file commits require rollback journals on both databases.
        for schema in ('main', 'audit'):
            if db.execute('PRAGMA ' + schema + '.journal_mode').fetchone()[0] not in ('delete', 'persist', 'truncate'):
                raise ValueError('Rollback journal required')
        db.execute('BEGIN IMMEDIATE')
        raw = dict(db.execute('SELECT key,value FROM main.directory'))
        profiles = json.loads(raw['profiles'])
        if not isinstance(profiles, dict) or not profiles or not all(isinstance(r, dict) for r in profiles.values()):
            raise ValueError('Invalid creator directory')
        refs = set(re.findall('[0-9a-f]{64}', ' '.join(raw.values())))
        if db.execute("SELECT 1 FROM audit.sqlite_master WHERE name='source_candidates'").fetchone():
            for row in db.execute('SELECT original,hash FROM audit.source_candidates'):
                refs.update(row)
        db.execute('CREATE TABLE IF NOT EXISTS audit.orphan_photos(hash TEXT PRIMARY KEY,since INTEGER)')
        db.execute('CREATE TABLE IF NOT EXISTS audit.retired_photos(hash TEXT PRIMARY KEY,mime TEXT,image BLOB)')
        active = {h for h, in db.execute('SELECT hash FROM main.photos')}
        retired = {h for h, in db.execute('SELECT hash FROM audit.retired_photos')}
        tracked = dict(db.execute('SELECT hash,since FROM audit.orphan_photos'))
        unused = active - refs
        db.executemany('DELETE FROM audit.orphan_photos WHERE hash=?', ((h,) for h in tracked.keys() - unused))
        db.executemany('INSERT INTO audit.orphan_photos VALUES (?,?)', ((h, now) for h in unused - tracked.keys()))
        due = {h for h in unused & tracked.keys() if now - tracked[h] >= 30 * 86400}
        restore = (refs & retired) - active
        for keys, src, dest in ((due, 'main.photos', 'audit.retired_photos'),
                                (restore, 'audit.retired_photos', 'main.photos')):
            for key in keys:
                mime, image = db.execute('SELECT mime,image FROM ' + src + ' WHERE hash=?', (key,)).fetchone()
                if hashlib.sha256(image).hexdigest() != key:
                    raise ValueError('Creator image digest mismatch')
                db.execute('INSERT INTO ' + dest + ' VALUES (?,?,?)', (key, mime, image))
                db.execute('DELETE FROM ' + src + ' WHERE hash=?', (key,))
                db.execute('DELETE FROM audit.orphan_photos WHERE hash=?', (key,))
        guard()
        return dict(pending=len(unused - due), retired=len(due), restored=len(restore))


def enqueue(state, key, books=None):
    """Coalesce repeated clicks. Only the worker reads archives or renders pixels."""
    if state.is_symlink() or not state.is_file() or state.stat().st_nlink != 1:
        raise ValueError('Invalid creator state')
    with closing(sqlite3.connect(state.as_uri() + '?mode=rw', uri=True, timeout=1)) as db, db:
        if books is None:
            db.execute('CREATE TABLE IF NOT EXISTS art_requests(key TEXT PRIMARY KEY)')
            db.execute('INSERT OR IGNORE INTO art_requests VALUES (?)', (key,))
        else:
            db.execute('CREATE TABLE IF NOT EXISTS rescan_requests(book INTEGER PRIMARY KEY, uuid TEXT)')
            db.executemany('INSERT OR REPLACE INTO rescan_requests VALUES (?,?)', books.items())
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='source_checks'").fetchone():
                db.execute("UPDATE source_checks SET after_time=-1 WHERE key=? AND status IN ('ok','identity','404')",
                           (key,))


def artwork_requests(state, completed=()):
    if not state.is_file() or state.is_symlink() or state.stat().st_nlink != 1:
        return ()
    with closing(sqlite3.connect(state.as_uri() + '?mode=rw', uri=True, timeout=1)) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='art_requests'").fetchone():
            return ()
        db.executemany('DELETE FROM art_requests WHERE key=?', ((k,) for k in completed))
        return tuple(k for k, in db.execute('SELECT key FROM art_requests ORDER BY rowid LIMIT 3'))


class _Deferred(Exception):
    pass


def _pause(app, deadline):
    # Reserve a full Swift timeout plus time for image preparation and registration.
    if time.monotonic() >= deadline - OCR_TIMEOUT - 10:
        return 'time'
    if not app:
        return None
    with read_only(Path(app)) as db:
        if db.execute("SELECT 1 FROM comic_history WHERE updated_at>=datetime('now','-2 minutes') LIMIT 1").fetchone():
            return 'reading'
        if db.execute("SELECT 1 FROM reading_activity WHERE end_ms>=? LIMIT 1",
                      (int(time.time() - 120) * 1000,)).fetchone():
            return 'reading'
    if os.getloadavg()[0] >= (os.cpu_count() or 1) * 0.85:
        return 'cpu'
    if sys.platform == 'darwin':
        try:
            vm = subprocess.check_output(['/usr/bin/vm_stat'], text=True, timeout=2)
            pages = sum(int(n) for n in re.findall(r'Pages (?:free|inactive):\s*(\d+)', vm))
            if pages * os.sysconf('SC_PAGE_SIZE') < 1536 * 1024**2:
                return 'memory'
        except (OSError, subprocess.SubprocessError):
            return 'memory'
    return None


def run_daily(catalog, library, edits, state, app=None, *, guard):
    import fcntl

    if state.is_symlink() or not state.is_file() or state.stat().st_nlink != 1 or any(
            state.samefile(p) for p in (catalog, library / 'metadata.db', edits) if p.exists()):
        raise ValueError('A dedicated discovery database is required')
    deadline = time.monotonic() + 120

    def check():
        guard()
        if time.monotonic() >= deadline:
            raise _Deferred

    report = {}
    with state.with_suffix('.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'busy': True}
        for phase, action in (
                ('photos', lambda: recycle(catalog, state, int(time.time()), check)),
                ('discovery', lambda: discover(catalog, library, state, edits=edits, limit=None,
                                               guard=check, pause=lambda: _pause(app, deadline))),
                ('registration', lambda: register(catalog, library, edits, state, guard=check)),
                ('merges', lambda: merge_counts(state, edits)),
                ('sources', lambda: refresh_sources(catalog, library, edits, state, limit=40, guard=check))):
            try:
                check()
                report[phase] = action()
            except _Deferred:
                report['deferred'] = True
                break
            except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as exc:
                report[phase] = {'error': type(exc).__name__}
    return report
