"""Offline similarity snapshot. The request path needs only SQLite and visible book UUIDs."""
import hashlib
import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path

_PAGE = 12


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def book_kind(tags, title):
    tags = set(map(normalize, tags))
    if '其他:單行本' in tags:
        return '單行本'
    if '分類:設定資料集' in tags:
        return '設定集'
    if '其他:畫集' in tags:
        return '設定集' if re.search('設定|資料集|guide|design works', normalize(title)) else '畫集'
    return '同人誌' if '分類:同人誌' in tags else '其他'


def scope_key(account, *, hidden_tags=(), include_ai=True):
    if not account:
        raise ValueError('An authenticated library/account key is required')
    policy = [str(account), sorted({normalize(t) for t in hidden_tags}), bool(include_ai)]
    return hashlib.sha256(json.dumps(policy).encode()).hexdigest()


def page(path, scope, book_id, allowed, limit=6, *, blocked=(), offset=0):
    """Read only enough chunks for the requested *visible* page. None means no snapshot."""
    result = {'same': [], 'similar': []}
    blocked = frozenset(blocked)
    if not scope or not allowed.get(book_id) or book_id in blocked or limit < 1 or offset < 0:
        return result
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=.05)) as db:
            db.execute('BEGIN')
            row = db.execute('SELECT uuid,data FROM picks WHERE scope=? AND book=?', (scope, book_id)).fetchone()
            if not row or row[0] != allowed[book_id]:
                return None
            part, seen = 0, {book_id}
            skip = dict.fromkeys(result, offset)
            while row:
                groups = json.loads(row[1])
                more = False
                for group, items in result.items():
                    for other, uuid, reason in groups[group]:
                        if len(items) == limit:
                            break
                        if not uuid or allowed.get(other) != uuid or other in blocked or other in seen:
                            continue
                        seen.add(other)
                        if skip[group]:
                            skip[group] -= 1
                        else:
                            items.append((other, reason))
                    more |= len(items) < limit and len(groups[group]) == _PAGE
                if not more:
                    break
                part += 1
                row = db.execute('SELECT part,data FROM pick_pages WHERE scope=? AND book=? AND part=?',
                                 (scope, book_id, part)).fetchone()
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        return None
    return result


def lookup(path, scope, book_id, allowed, limit=6, *, blocked=(), offset=0):
    return page(path, scope, book_id, allowed, limit, blocked=blocked, offset=offset) or {'same': [], 'similar': []}


def refresh(path, account, books, vectors, *, hidden_tags=(), include_ai=True, blocked=(), guard=None):
    """Build only from the account's authorized books. Publish changed rows in one transaction."""
    from scripts.discovery_rank import Catalog

    hidden_tags = tuple(hidden_tags)
    blocked = frozenset(blocked)
    scope = scope_key(account, hidden_tags=hidden_tags, include_ai=include_ai)
    catalog = Catalog({k: v for k, v in books.items() if k not in blocked}, vectors,
                      hidden_tags=hidden_tags, include_ai=include_ai)
    stats = dict(scope=scope, ranked=0, neighbors=0, written=0, removed=0)
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS picks (scope TEXT, book INTEGER, uuid TEXT, '
                   'data TEXT NOT NULL, state TEXT NOT NULL, PRIMARY KEY(scope,book))')
        db.execute('CREATE TABLE IF NOT EXISTS pick_pages (scope TEXT, book INTEGER, part INTEGER, '
                   'data TEXT NOT NULL, PRIMARY KEY(scope,book,part)) WITHOUT ROWID')
        db.execute('BEGIN IMMEDIATE')
        previous = {k: json.loads(v) for k, v in db.execute('SELECT book,state FROM picks WHERE scope=?', (scope,))}
        obsolete = previous.keys() - catalog.pos.keys()
        if obsolete:
            db.executemany('DELETE FROM pick_pages WHERE scope=? AND book=?', [(scope, k) for k in obsolete])
            db.executemany('DELETE FROM picks WHERE scope=? AND book=?', [(scope, k) for k in obsolete])
            stats['removed'] = len(obsolete)
        if not obsolete and len(previous) == len(catalog.ids) and all(
                previous.get(k, {}).get('input') == catalog.stamp[k] for k in catalog.ids):
            return stats
        stats['neighbors'] = catalog.prepare(previous, guard=guard)
        for index, key in enumerate(catalog.ids):
            if guard and index % 64 == 0:
                guard()
            old = previous.get(key, {})
            state = catalog.state(key)
            if old == state:
                continue
            encoded = json.dumps(state, separators=(',', ':'))
            if old.get('dependencies') == state['dependencies']:
                db.execute('UPDATE picks SET state=? WHERE scope=? AND book=?', (encoded, scope, key))
            else:
                groups = catalog.rank(key)
                db.execute('DELETE FROM pick_pages WHERE scope=? AND book=?', (scope, key))
                for start in range(0, max(1, *map(len, groups.values())), _PAGE):
                    chunk = {group: [(i, books[i]['uuid'], reason) for i, reason in items[start:start + _PAGE]]
                             for group, items in groups.items()}
                    data = json.dumps(chunk, ensure_ascii=False, separators=(',', ':'))
                    if not start:
                        db.execute('INSERT OR REPLACE INTO picks(scope,book,uuid,data,state) VALUES (?,?,?,?,?)',
                                   (scope, key, books[key]['uuid'], data, encoded))
                    else:
                        db.execute('INSERT INTO pick_pages VALUES (?,?,?,?)', (scope, key, start // _PAGE, data))
                stats['ranked'] += 1
            stats['written'] += 1
        if guard:
            guard()
    return stats
