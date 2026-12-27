"""Reversible author redirects. The imported snapshot and both authors' edits stay intact."""
import hashlib
import json
import re
import secrets
import sqlite3
from contextlib import closing

from flask import abort

from . import creator_directory as directory
from .creator_review import require_admin


def overlay(cx, data):
    if not cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='creator_merges'").fetchone():
        return data
    profiles = data['profiles']
    redirects, groups, joined = {}, {}, {}
    for alias, owner, operation, created in cx.execute(
            'SELECT alias,canonical,operation,created FROM creator_merges ORDER BY rowid'):
        if any(profiles.get(k, {}).get('kind') != '作者' for k in (owner, alias)):
            continue
        redirects[alias] = owner
        group = groups.setdefault(operation, dict(operation=operation, canonical=owner, created=created,
                                                  aliases=[], names=[]))
        group['aliases'].append(alias)
        group['names'].append(profiles[alias]['name'])
        joined.setdefault(owner, []).append(alias)
    if not redirects:
        return data

    original = {k: redirects.get(v, v) for k, v in data['original'].items()}
    for owner, aliases in joined.items():
        main = profiles[owner]
        rows = [main] + [profiles.pop(k) for k in aliases]
        names = {directory.fold(main['name']): main['name']}
        for row in rows:
            for name in [row['name'], *row['aliases']]:
                names.setdefault(directory.fold(name), name)
        merged = dict(main, aliases=list(names.values())[1:], editable_aliases=main['aliases'],
                      editable_books=main['books'])
        for field in ('related', 'spell', 'previous'):
            merged[field] = list(dict.fromkeys(v for row in rows for v in row.get(field, ())))
        for field in ('primary', 'urls'):
            merged[field] = [item for row in rows for item in row[field]]
        merged['books'] = sorted({book for row in rows for book in row['books']})
        merged['ids'] = list(dict.fromkeys(i for key, row in zip([owner, *aliases], rows)
                                           for i in [int(key[1:]), *row.get('ids', ())]))
        original.update({str(i): owner for i in merged['ids']})
        merged['terms'] = directory.terms(merged)
        profiles[owner] = merged

    for key, row in profiles.items():
        if any(k in redirects for k in row['related']):
            related = dict.fromkeys(redirects.get(k, k) for k in row['related'])
            related.pop(key, None)
            profiles[key] = dict(row, related=list(related))
    books = data['books'].copy()
    for book, row in books.items():
        if any(k in redirects for k, _ in row['credits']):
            # Preserve the original byline, including for single-credit metadata checks.
            credits = {}
            for key, label in row['credits']:
                credits.setdefault(redirects.get(key, key), label)
            books[book] = dict(row, credits=[[k, name] for k, name in credits.items()])
    return dict(data, books=books, original=original, redirects=redirects, merges=list(groups.values()))


def active(data):
    require_admin()
    groups = data.get('merges', [])
    if not groups:
        return []
    titles = directory.visible(data)
    return [g for g in reversed(groups) if any(b in titles for b in data['profiles'][g['canonical']]['books'])]


def preview(data, canonical, aliases):
    require_admin()
    if not isinstance(aliases, (list, tuple)) or not 1 <= len(aliases) <= 50:
        abort(400)
    keys = [canonical, *aliases]
    if (not all(isinstance(k, str) and re.fullmatch(r'a-?[1-9][0-9]*', k) for k in keys)
            or len(set(keys)) != len(keys)):
        abort(400)
    redirects = data.get('redirects', {})
    if redirects.keys() & set(keys) or set(redirects.values()).intersection(aliases):
        abort(409, '作者已合併，請先復原原有合併。')
    rows = [data['profiles'].get(k) for k in keys]
    if any(not r or r['kind'] != '作者' or not r['books'] for r in rows):
        abort(404)
    ids = {b for row in rows for b in row['books']}
    if not ids <= directory.visible(data, ids).keys():
        abort(404)
    fields = ('name', 'aliases', 'revision', 'image', 'banner', 'books', 'primary', 'urls', 'ids')
    version = [keys, [[r.get(f) for f in fields] for r in rows], [data['books'][str(b)]['uuid'] for b in sorted(ids)]]
    return dict(canonical=canonical, aliases=list(aliases), books=len(ids),
                conflicts=[k for k, r in zip(keys, rows) if r.get('revision')],
                version=hashlib.sha256(json.dumps(version, sort_keys=True).encode()).hexdigest())


def merge(canonical, aliases, version, *, confirmed=False):
    require_admin()
    path = directory.sidecar('edits')
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    operation = secrets.token_hex(16)
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        data = directory.catalog()
        if not data:
            abort(404)
        plan = preview(data, canonical, aliases)
        if plan['version'] != version or (plan['conflicts'] and not confirmed):
            abort(409, '請重新核對作者與人工設定。')
        db.execute('CREATE TABLE IF NOT EXISTS creator_merges(alias TEXT PRIMARY KEY, canonical TEXT NOT NULL, '
                   'operation TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP, CHECK(alias<>canonical))')
        db.executemany('INSERT INTO creator_merges(alias,canonical,operation) VALUES (?,?,?)',
                       [(alias, canonical, operation) for alias in aliases])
    directory.edited_catalog.cache_clear()
    return operation


def undo(operation):
    require_admin()
    path = directory.sidecar('edits')
    if not path.is_file():
        abort(409)
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        data = directory.catalog()
        if not data or not any(g['operation'] == operation for g in active(data)):
            abort(409, '合併紀錄已更新，請重新載入。')
        db.execute('DELETE FROM creator_merges WHERE operation=?', (operation,))
    directory.edited_catalog.cache_clear()
