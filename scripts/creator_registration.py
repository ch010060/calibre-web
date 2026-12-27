"""Attach new works to the local directory after discovery. Never write editorial decisions."""
from collections import defaultdict
from contextlib import closing
import json
import sqlite3
import unicodedata

from .creator_backdrops import fingerprint
from .creator_banners import read_only
from .creator_discovery import _contacts, _fold, _inventory


def _index(db, profiles, edited):
    aliases, accounts = {}, defaultdict(set)
    if edited:
        tables = {k for k, in db.execute("SELECT name FROM manual.sqlite_master WHERE type='table'")}
        if 'edits' in tables:
            aliases = {k: json.loads(v) for k, v in db.execute(
                'SELECT key,aliases FROM manual.edits WHERE aliases IS NOT NULL')}
        if 'creator_links' in tables:
            for key, links in db.execute('SELECT key,links FROM manual.creator_links'):
                for link in json.loads(links):
                    accounts[key].update(_contacts(link))
    authors, groups = defaultdict(set), defaultdict(set)
    for key, row in profiles.items():
        names = [row['name'], *aliases.get(key, row['aliases']), *row.get('previous', ())]
        if row['kind'] == '社團':
            for name in names + row.get('spell', []):
                groups[_fold(name)].add(key)
        elif not row.get('skip_banner'):
            for name in names:
                authors[_fold(name)].add(key)
            for _, url in row['primary']:
                accounts[key].update(_contacts(url))
    return authors, accounts, groups


def _hints(db, inventory):
    tables = {k for k, in db.execute("SELECT name FROM scan.sqlite_master WHERE type='table'")}
    ignored = set(db.execute('SELECT left_key,right_key FROM scan.ignored_pairs')) if 'ignored_pairs' in tables else set()
    hidden = {k for k, in db.execute('SELECT id FROM scan.dismissed')} if 'dismissed' in tables else set()
    current = {b: status for b, uid, digest, status in db.execute(
        "SELECT book,uuid,fingerprint,status FROM scan.discovery_books")
        if b in inventory and (uid, digest) == inventory[b][:2]}
    contacts, circles, denied = defaultdict(set), defaultdict(set), set()
    for book, key, kind, value, proof in db.execute(
            "SELECT book,key,kind,value,evidence FROM scan.discovery_candidates "
            "WHERE kind IN ('circle','account','new_author')"):
        # An explicit retry can still have valid evidence from the same archive.
        if book not in current:
            continue
        if kind == 'account' and key:
            contacts[key].add(value)
        if fingerprint([key, kind, value, book, inventory[book][0], proof]) in hidden:
            if kind == 'new_author':
                denied.add(key)
        elif kind == 'circle' and json.loads(proof).get('source') == 'ocr':
            circles[book].add(_fold(value))
    waiting = {aid for i, (_, _, authors, _) in inventory.items() if current.get(i) != 'done'
               for aid, _ in authors}
    return ignored, waiting, contacts, circles, denied


def _circles(library, groups, ocr):
    labels, doujin = defaultdict(set), set()
    with read_only(library / 'metadata.db') as db:
        for book, tag in db.execute('SELECT l.book,t.name FROM books_tags_link l JOIN tags t ON t.id=l.tag'):
            prefix, _, name = unicodedata.normalize('NFKC', tag).partition(':')
            if prefix in ('社團', 'サークル', 'group') and 0 < len(name.strip()) <= 120:
                labels[book].add(name.strip())
            elif prefix == '分類' and name == '同人誌':
                doujin.add(book)
        published = dict(db.execute(
            'SELECT l.book,p.name FROM books_publishers_link l JOIN publishers p ON p.id=l.publisher'))
    # Resolve evidence across the whole batch before linking any publisher-only works.
    known = set(groups) | {_fold(name) for names in labels.values() for name in names}
    for book in doujin & published.keys():
        name = _fold(published[book])
        if not labels.get(book) and name in ocr.get(book, ()):
            known.add(name)
    for book in doujin & published.keys():
        if not labels.get(book) and _fold(published[book]) in known:
            labels[book].add(published[book].strip())
    return labels, doujin - published.keys()


def _profile(name, kind):
    return dict(name=name, kind=kind, books=[], related=[], aliases=[], image='', primary=[], urls=[], proof=[])


def _append(row, field, value):
    items = row.setdefault(field, [])
    if value not in items:
        items.append(value)


def _unlink(profiles, row, book):
    for key in [k for k, _ in row['credits']] + row['circles']:
        profiles[key]['books'].remove(book)


def _relations(profiles, books):
    # Only pairs added here may be retired after a byline correction or deletion.
    pairs = defaultdict(set)
    for row in books.values():
        if row.get('registered') and (len(row['credits']) == 1 or len(row['circles']) == 1):
            for group in row['circles']:
                pairs[group].update(k for k, _ in row['credits'])
    for group, circle in profiles.items():
        if circle['kind'] != '社團':
            continue
        current = pairs[group]
        managed = set(circle.get('auto_members', ()))
        for key in managed - current:
            circle['related'].remove(key)
            circle['members'].remove(int(key[1:]))
            profiles[key]['related'].remove(group)
        managed.intersection_update(current)
        for key in sorted(current):
            aid = int(key[1:])
            if (key not in circle['related'] and group not in profiles[key]['related']
                    and aid not in circle.get('members', ())):
                managed.add(key)
                _append(circle, 'related', key)
                _append(circle, 'members', aid)
                _append(profiles[key], 'related', group)
        if managed or 'auto_members' in circle:
            circle['auto_members'] = sorted(managed)


def _sync(db, data, library, inventory, edited, report):
    from cps.home_ranking import is_generic_author

    profiles, books, original = data['profiles'], data['books'], data['original']
    names, accounts, groups = _index(db, profiles, edited)
    ignored, waiting, contacts, ocr, denied = _hints(db, inventory)
    labels, unpublished = _circles(library, groups, ocr)

    def resolve(aid, name):
        if str(aid) in original:
            return original[str(aid)]
        raw = 'a' + str(aid)
        if raw in denied or raw in profiles:
            return None
        matches = names.get(_fold(name), set())
        if len(matches) != 1:
            return raw
        owner, = matches
        if (_fold(profiles[owner]['name']) == _fold(name)
                or tuple(sorted((owner, raw))) in ignored or contacts[raw] - accounts[owner]):
            return raw
        # A later book in the same import may supply a conflicting account.
        return None if aid in waiting else owner

    for book, (uid, _, authors, _) in inventory.items():
        old = books.get(str(book))
        if old and old.get('uuid') == uid and not old.get('registered'):
            continue  # Curated bylines can intentionally differ from Calibre.
        byline = [(aid, resolve(aid, name), name) for aid, name in authors if not is_generic_author(name)]
        if any(not key for _, key, _ in byline):
            report['deferred'] += 1
            continue
        credits = {}
        for aid, key, name in byline:
            if key not in profiles:
                profiles[key] = _profile(name, '作者')
                report['authors'] += 1
            if profiles[key].get('skip_banner'):
                continue
            if str(aid) not in original:
                original[str(aid)] = key
                _append(profiles[key], 'ids', aid)
                report['aliases'] += int(key != 'a' + str(aid))
            credits.setdefault(key, name)
        circles = []
        if book in unpublished and not labels.get(book):
            for value in ocr.get(book, ()):
                matches = groups.get(value, set())
                if len(matches) == 1:
                    group, = matches
                    circle = profiles[group]
                    confirmed = set(circle['related']).difference(circle.get('auto_members', ()))
                    if credits.keys() & confirmed:
                        labels[book].add(profiles[group]['name'])
        for label in sorted(labels.get(book, ())):
            value = _fold(label)
            if not value or is_generic_author(label) or len(groups[value]) > 1:
                continue
            if not groups[value]:
                key = 'g' + fingerprint(value)[:16]
                if key in profiles:
                    raise ValueError('Circle key conflict')
                groups[value].add(key)
                profiles[key] = _profile(label, '社團')
                report['circles'] += 1
            group, = groups[value]
            if group not in circles:
                circles.append(group)
        row = dict(uuid=uid, credits=[[k, v] for k, v in credits.items()], circles=circles, registered=True)
        if not credits:
            row['single_credit'] = True
        if row == old:
            continue
        if old:
            _unlink(profiles, old, book)
        books[str(book)] = row
        for key in [*credits, *circles]:
            _append(profiles[key], 'books', book)
        report['books'] += 1
    if report['books'] or report['removed']:
        _relations(profiles, books)


def register(catalog, library, edits, state, *, guard, cleanup=True):
    report = dict(books=0, authors=0, aliases=0, circles=0, deferred=0, removed=0)
    for path in (catalog, state, edits):
        if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
            raise ValueError('Unsafe creator database')
    inventory = _inventory(library.resolve())
    guard()
    with closing(sqlite3.connect(catalog.resolve().as_uri() + '?mode=rw', uri=True, timeout=1)) as db, db:
        db.execute('PRAGMA trusted_schema=OFF')
        if db.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('Unknown creator snapshot format')
        db.execute('ATTACH DATABASE ? AS scan', (state.resolve().as_uri() + '?mode=ro',))
        edited = edits.is_file()
        if edited:
            db.execute('ATTACH DATABASE ? AS manual', (edits.resolve().as_uri() + '?mode=ro',))
        db.execute('BEGIN')
        data = {k: json.loads(v) for k, v in db.execute('SELECT key,value FROM main.directory')}
        books = data['books']
        if books and not any(books.get(str(i), {}).get('uuid') == row[0] for i, row in inventory.items()):
            raise ValueError('Unrelated creator directory')
        for bid in list(books):
            if cleanup and books[bid].get('registered') and int(bid) not in inventory:
                _unlink(data['profiles'], books.pop(bid), int(bid))
                report['removed'] += 1
        if not report['removed'] and not any(
                books.get(str(i), {}).get('uuid') != row[0] or books[str(i)].get('registered')
                for i, row in inventory.items()):
            return report
        _sync(db, data, library, inventory, edited, report)
        if report['books'] or report['removed']:
            db.executemany('UPDATE main.directory SET value=? WHERE key=?',
                           ((json.dumps(data[k], ensure_ascii=False), k) for k in ('original','profiles','books')))
            guard()
    return report
