"""Creator state in the same generation as app.db. Rendered artwork is a disposable cache."""
import os
import subprocess
import sys
from contextlib import closing
from itertools import zip_longest
from pathlib import Path

from . import database_maintenance as dbm

PRIMARY = ('creators.v2.db', 'creators.db')
NAMES = frozenset((*PRIMARY, 'creators.edits.db', 'creators.discovery.db', 'creators.pixiv.db'))


def paths(app):
    """Map fixed archive names to the active directory and its enabled sidecars."""
    override = os.environ.get('CALIBRE_WEB_CREATORS')
    primary = Path(override).absolute() if override else app.with_name(PRIMARY[0])
    if not override and not primary.exists() and not primary.is_symlink():
        primary = app.with_name(PRIMARY[1])
    current = PRIMARY[0] if primary.name == PRIMARY[0] else PRIMARY[1]
    base = primary.with_name(PRIMARY[1]) if current == PRIMARY[0] else primary
    result = {}
    for name in sorted(NAMES):
        if name in PRIMARY and name != current:
            continue
        path = primary if name == current else base.with_suffix(name[len('creators'):])
        if path.is_symlink():
            raise dbm.MaintenanceError('backup')
        if not path.exists():
            continue
        if (not path.is_file() or path.resolve(strict=True) != path or not path.stat().st_size
                or path.stat().st_nlink != 1 or path.samefile(app)
                or any(Path(str(path) + ext).is_symlink() for ext in ('-wal', '-shm', '-journal'))):
            raise dbm.MaintenanceError('backup')
        result[name] = path
    if override and current not in result:
        raise dbm.MaintenanceError('backup')
    return result


def stamps(app):
    return {name: dbm._catalog_stamp(path) for name, path in paths(app).items()}


def save(app, folder):
    before = stamps(app)
    for name, source in paths(app).items():
        target = folder / name
        # A rollback-journal read lock prevents commits during the APFS clone.
        # WAL databases always go through SQLite to include committed frames.
        if sys.platform == 'darwin':
            with closing(dbm._connect(source)) as db:
                db.execute('BEGIN')
                db.execute('SELECT count(*) FROM sqlite_master').fetchone()
                if db.execute('PRAGMA journal_mode').fetchone()[0] in ('delete', 'truncate', 'persist'):
                    result = subprocess.run(['/bin/cp', '-c', str(source), str(target)], check=False)
                    if result.returncode:
                        raise dbm.MaintenanceError('backup')
                    target.chmod(0o600)
                    with closing(dbm._connect(target)) as copy:
                        dbm._verify(copy)
                    continue
        target.touch(mode=0o600, exist_ok=False)
        dbm._copy(source, target)
    if before != stamps(app):
        raise dbm.MaintenanceError('changed')
    return before


def unchanged(app, folder, hashes):
    from . import snapshots

    before = stamps(app)
    previous = NAMES.intersection(hashes)
    missing = previous - before.keys()
    if missing and not (missing == {'creators.db'} and 'creators.v2.db' in before):
        # A disconnected or lost database must not age out its last good copy.
        raise dbm.MaintenanceError('creator_mismatch')
    if set(before) != previous:
        return False
    for name, path in paths(app).items():
        if before[name][1] is None and snapshots._sha(path) == hashes[name]:
            continue
        with closing(dbm._connect(path)) as live, closing(snapshots._open(folder / name)) as saved:
            live.execute('BEGIN')
            if any(a != b for a, b in zip_longest(dbm._contents(live, 'main', raw=True),
                                                  dbm._contents(saved, 'main', raw=True))):
                return False
    return before == stamps(app)
