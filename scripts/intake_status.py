"""Small shared interface for the standalone tag runner and the web worker (stdlib only)."""
from collections import Counter
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3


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
