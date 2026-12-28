"""Small shared interface for the standalone tag runner and the web worker (stdlib only)."""
from collections import Counter
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time


# The web worker and discovery share a process. Never write a heartbeat on the request path.
_activity = {}


def gallery_path(app, library):
    source = Path(app).resolve()
    key = sha256(library.encode()).hexdigest()[:16]
    return source.with_name('.' + source.name + '.gallery-' + key + '.db')


def queue_gallery(app, library):
    """Coalesce changes under the existing intake lock. No Flask or AI dependencies."""
    path = gallery_path(app, library).with_suffix('.pending')
    try:
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600))
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError('Invalid discovery marker')
    return path


def note_activity(kind):
    _activity[kind] = time.monotonic()


def foreground():
    now = time.monotonic()
    for kind, seconds in (('reading', 120), ('search', 15)):
        if 0 <= now - _activity.get(kind, -float('inf')) < seconds:
            return kind


def pressure(db):
    # The standalone tag runner cannot see the web worker's in-memory timers.
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'comic_history' in tables and db.execute(
            "SELECT 1 FROM comic_history WHERE updated_at>=datetime('now','-2 minutes') LIMIT 1").fetchone():
        return 'reading'
    if 'reading_activity' in tables and db.execute(
            "SELECT 1 FROM reading_activity WHERE end_ms>=? LIMIT 1", (int(time.time() - 120) * 1000,)).fetchone():
        return 'reading'
    if hasattr(os, 'getloadavg') and os.getloadavg()[0] >= (os.cpu_count() or 1) * 0.85:
        return 'cpu'
    if sys.platform == 'darwin':
        try:
            vm = subprocess.check_output(['/usr/bin/vm_stat'], text=True, timeout=2)
            pages = sum(int(n) for n in re.findall(r'Pages (?:free|inactive):\s*(\d+)', vm))
            if pages * os.sysconf('SC_PAGE_SIZE') < 1536 * 1024**2:
                return 'memory'
        except (OSError, subprocess.SubprocessError):
            return 'memory'


@contextmanager
def worker_lock(app, *, wait=False):
    # Only POSIX hosts support the offline runner. Never hold a SQLite transaction over inference.
    if os.name != 'posix' or not app or not Path(app).is_file():
        yield
        return
    import fcntl
    source = Path(app).resolve()
    path = source.with_name('.' + source.name + '.intake.lock')
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'r+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Store:
    """Compare-and-swap only the processing fields, preserving the signed-off intake results."""

    def __init__(self, path, library):
        if path.is_symlink() or path.stat().st_nlink != 1:
            raise ValueError('Invalid intake database')
        self.path = path.as_uri()
        self.library = library
        with closing(sqlite3.connect(self.path + '?mode=ro', uri=True)) as db:
            self.rows = {key: (sig, raw) for key, sig, raw in db.execute(
                'SELECT book,signature,receipt FROM intake WHERE library=?', (library,))}
        self.books = {key: json.loads(sig) for key, (sig, _) in self.rows.items()}
        self.receipts = {key: json.loads(raw) for key, (_, raw) in self.rows.items()}

    def publish(self, results, *, guard=None):
        updates = []
        totals = {}
        for key, change in results.items():
            row = self.receipts[key]
            old = row.get('processing', {})
            new = dict(old, **change)
            for field in ('tags', 'creator', 'discovery'):
                if field in new:
                    totals.setdefault(field, Counter())[new[field]] += 1
            if new != old:
                encoded = json.dumps(dict(row, processing=new), sort_keys=True)
                updates.append((encoded, self.library, key, *self.rows[key]))
        if updates:
            with closing(sqlite3.connect(self.path + '?mode=rw', uri=True)) as db, db:
                db.execute('PRAGMA trusted_schema=OFF')
                result = db.executemany('UPDATE intake SET receipt=? WHERE library=? AND book=? '
                                        'AND signature=? AND receipt=?', updates)
                if result.rowcount != len(updates):
                    raise RuntimeError('Intake changed during processing')
                if guard:
                    guard()
        return dict(totals, updated=len(updates))
