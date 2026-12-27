"""Offline Apple Vision analysis for creator covers. Only box geometry is cached."""
import json
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path


def prune_vision(db, live):
    """Drop geometry only inside a completed artwork refresh, in the same transaction."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='vision_v2'").fetchone():
        unused = [(digest,) for digest, in db.execute('SELECT sha256 FROM vision_v2') if digest not in live]
        db.executemany('DELETE FROM vision_v2 WHERE sha256=?', unused)


def analyze(paths, cache):
    """Return saliency and text boxes as normalized [midX, midY, width, height] from top left."""
    if not all(re.fullmatch('[a-f0-9]{64}', key) for key in paths):
        raise ValueError('Expected SHA-256 cover fingerprints')
    results, missing = {}, {}
    with closing(sqlite3.connect(cache)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS vision_v2 (sha256 TEXT PRIMARY KEY, boxes TEXT NOT NULL)')
        for digest, path in paths.items():
            row = db.execute('SELECT boxes FROM vision_v2 WHERE sha256 = ?', (digest,)).fetchone()
            if row:
                results[digest] = json.loads(row[0])
            else:
                missing[digest] = str(path)
        if missing:
            try:
                batch = subprocess.run(
                    ['/usr/bin/swift', str(Path(__file__).with_suffix('.swift'))],
                    input=json.dumps(missing), text=True, capture_output=True, check=True,
                )
            except OSError as error:
                raise RuntimeError('Apple Vision requires macOS and Swift') from error
            except subprocess.CalledProcessError as error:
                raise RuntimeError(f'Apple Vision failed (exit {error.returncode})') from error
            rows = json.loads(batch.stdout)
            db.executemany('INSERT OR IGNORE INTO vision_v2 VALUES (?, ?)',
                           ((key, json.dumps(boxes)) for key, boxes in rows.items()))
            results.update(rows)
    return results
