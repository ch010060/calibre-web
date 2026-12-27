"""Incremental, suggestion-only creator discovery for a local Calibre library."""
import base64
import json
import re
import sqlite3
import subprocess
import time
import unicodedata
import zipfile
import zlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from io import BytesIO
from pathlib import Path

from .creator_backdrops import LIMIT, fingerprint, read_art
from .creator_banners import read_only
from .intake_status import foreground

OCR_TIMEOUT = 30


class _Busy(Exception):
    pass


def _yield_to_reader():
    reason = foreground()
    if reason:
        raise _Busy(reason)


def _vision(images):
    command = ['/usr/bin/swift', str(Path(__file__).with_suffix('.swift'))]
    if Path('/usr/sbin/taskpolicy').is_file():
        command[:0] = ['/usr/sbin/taskpolicy', '-b']
    payload = json.dumps(images)
    _yield_to_reader()
    job = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True)
    # Keep one uninterrupted stdin writer even when an image exceeds the pipe buffer.
    with job, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            transfer = pool.submit(job.communicate, payload, timeout=OCR_TIMEOUT)
            while not wait([transfer], timeout=0.1).done:
                _yield_to_reader()
            output, _ = transfer.result()
        except BaseException:
            job.kill()
            raise
    if job.returncode:
        raise subprocess.CalledProcessError(job.returncode, command)
    return json.loads(output)


def _ocr(path):
    images = {}
    with zipfile.ZipFile(path) as book:
        pages = sorted((f for f in book.infolist() if f.filename.lower().endswith(
            ('.jpg', '.jpeg', '.webp', '.png', '.avif')) and not f.filename.startswith('__MACOSX/')),
            key=lambda f: [int(x) if x.isdecimal() else x.lower() for x in re.split(r'(\d+)', f.filename)])
        for index in dict.fromkeys([len(pages) - n for n in (2, 3, 4, 1)] + [1]):
            if not 0 <= index < len(pages):
                continue
            _yield_to_reader()
            page = pages[index]
            if page.file_size > LIMIT or page.flag_bits & 1:
                continue
            with book.open(page) as src:
                raw = src.read(LIMIT + 1)
            image = read_art(raw) if len(raw) <= LIMIT else None
            if image is None:
                continue
            image.thumbnail((2200, 2200))
            output = BytesIO()
            image.save(output, 'JPEG', quality=88)
            images[str(index + 1)] = base64.b64encode(output.getvalue()).decode('ascii')
    if not images:
        raise ValueError('No usable page for local OCR')
    return _vision(images)


_HANDLE = r'[A-Za-z0-9_]{1,15}'
_ACCOUNTS = (
    (r'(?:twitter|x)\.com/(' + _HANDLE + ')', 'https://x.com/'),
    (r'(?:Twitter|ツイッター|推特|X)[ :]*@(' + _HANDLE + ')', 'https://x.com/'),
    (r'pixiv\.net/(?:[a-z]{2}/)?(?:users/|member\.php\?id=)([1-9][0-9]{0,14})', 'https://www.pixiv.net/users/'),
    (r'pixiv\s*ID[ :=]+([1-9][0-9]{0,14})', 'https://www.pixiv.net/users/'),
    (r'plurk\.com/([a-z0-9_]{1,30})', 'https://www.plurk.com/'),
    (r'doujin\.com\.tw/authors/info/([1-9][0-9]{0,14})', 'https://www.doujin.com.tw/authors/info/'),
    (r'([a-z0-9-]{1,63})\.fanbox\.cc', 'https://{}.fanbox.cc/'),
)
_CONTACTS = [(re.compile(r'(?:^|(?<=[\s:【(、]))(?:https?://)?(?:www\.)?' + expr +
                         r'(?=$|[/?#\s,、。】)])', re.I | re.ASCII), base)
             for expr, base in _ACCOUNTS]
_NAME = re.compile(r'^(作者|著者|作畫|作画|繪師|筆名|別名|旧名|舊名|サークル名?|社團名?)\s*[:/ ]\s*([^@/:|]{1,48})$')
_EXCLUDE = re.compile(r'封面設計|翻譯|印刷|ゲスト|guest|校對|特別感謝|協力|裝幀|編集|翻訳|譯者|出版社|design', re.I)


def _contacts(text):
    for pattern, base in _CONTACTS:
        for match in pattern.finditer(text):
            token = match[1].lower()
            if token not in ('www', 'home', 'share', 'intent', 'login', 'search', 'i', 'settings', 'explore'):
                yield base.format(token) if '{}' in base else base + token


def _fold(text):
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())


def _indexes(data):
    owners = defaultdict(set)
    names = {}
    for key, row in data['profiles'].items():
        if row['kind'] != '作者':
            continue
        names[key] = {_fold(s) for s in [row['name'], *row['aliases'], *row.get('previous', [])]}
        for name in names[key]:
            owners[name].add(key)
        for _, url in row['primary']:
            for value in _contacts(url):
                owners[value].add(key)
    return owners, names


def _candidates(credits, pages, original, owners, names):
    results = {}

    def add(key, kind, value, source, page=0):
        evidence = json.dumps(dict(source=source, page=page, role=kind), ensure_ascii=False)
        results.setdefault((key, kind, value), evidence)
        if not key or kind == 'circle':
            return
        matches = owners.get(value if kind == 'account' else _fold(value), set())
        if len(matches) == 1 and key not in matches:
            proof = dict(source=source, page=page, role=kind, match=value)
            results.setdefault((key, 'merge', next(iter(matches))), json.dumps(proof, ensure_ascii=False))

    keys = set()
    for aid, label in credits:
        if label == 'Unknown':
            continue
        key = original.get(str(aid), 'a' + str(aid))
        keys.add(key)
        if key not in names:
            add(key, 'new_author', label, 'metadata')
        elif _fold(label) not in names[key]:
            add(key, 'rename', label, 'metadata')
    # A shared colophon or circle does not establish authorship for a particular member.
    key = next(iter(keys)) if len(keys) == 1 else ''
    for page, (lines, qr) in pages.items():
        for source, rows in (('ocr', lines), ('qr', qr)):
            for line in rows:
                text = unicodedata.normalize('NFKC', line).strip()
                if not text or len(text) > 512 or _EXCLUDE.search(text):
                    continue
                match = _NAME.fullmatch(text)
                if match and match[2].strip():
                    value = match[2].strip()
                    if match[1].startswith(('社團', 'サークル')):
                        add(key, 'circle', value, source, int(page))
                    elif _fold(value) not in names.get(key, ()):
                        add(key, 'alias', value, source, int(page))
                for account in _contacts(text):
                    if not key or key not in owners.get(account, ()):
                        add(key, 'account', account, source, int(page))
    return results


def _inventory(library):
    credits = defaultdict(list)
    with read_only(library / 'metadata.db') as cx:
        cx.execute('BEGIN')
        for book, author, name in cx.execute('SELECT l.book, a.id, a.name FROM books_authors_link l '
                                             'JOIN authors a ON l.author=a.id ORDER BY l.book,a.id'):
            credits[book].append((author, name.replace('|', ',')))
        rows = cx.execute("SELECT b.id,b.uuid,b.path,d.name FROM books b LEFT JOIN data d "
                          "ON d.book=b.id AND d.format='CBZ' WHERE b.uuid IS NOT NULL").fetchall()
    # Release Calibre's read lock before traversing the media volume.
    result = {}
    for book, uid, folder, name in rows:
        if not uid:
            continue
        path = None
        stamp = None
        if name:
            path = library / folder / (name + '.cbz')
            try:
                resolved = path.resolve()
                if resolved.is_relative_to(library) and resolved.is_file():
                    stat = resolved.stat()
                    stamp = (stat.st_size, stat.st_mtime_ns)
            except (OSError, RuntimeError, ValueError):
                pass
        result[book] = (uid, fingerprint([uid, credits[book], bool(name), stamp]), credits[book], path)
    return result


def _prepare(cx, inventory, books, rescan, *, retry_only=False):
    if not retry_only and cx.execute("SELECT 1 FROM sqlite_master WHERE name='rescan_requests'").fetchone():
        requests = cx.execute('SELECT book,uuid FROM rescan_requests').fetchall()
        if requests:
            rescan.update(book for book, uid in requests if book in inventory and inventory[book][0] == uid)
            cx.execute('DELETE FROM rescan_requests')
    cx.execute('CREATE TABLE IF NOT EXISTS discovery_books (book INTEGER PRIMARY KEY, uuid TEXT, '
               'fingerprint TEXT, status TEXT, retry_after INTEGER)')
    cx.execute('CREATE TABLE IF NOT EXISTS discovery_candidates (book INTEGER, key TEXT, kind TEXT, '
               'value TEXT, evidence TEXT, PRIMARY KEY(book,key,kind,value))')
    previous = dict(cx.execute('SELECT book,fingerprint FROM discovery_books'))
    bootstrapped = 0
    changed = []
    removed = set() if retry_only else previous.keys() - inventory.keys()
    for book, (uid, digest, _, _) in inventory.items():
        if previous.get(book) == digest and book not in rescan:
            continue
        baseline = (not previous and book not in rescan
                    and books.get(str(book), {}).get('uuid') == uid)
        bootstrapped += baseline
        changed.append((book, uid, digest, 'baseline' if baseline else 'queued', -1 if book in rescan else 0))
    invalid = removed | {r[0] for r in changed if previous.get(r[0]) != r[2]}
    cx.executemany('DELETE FROM discovery_candidates WHERE book=?', ((b,) for b in invalid))
    cx.executemany('DELETE FROM discovery_books WHERE book=?', ((b,) for b in removed))
    cx.executemany('INSERT OR REPLACE INTO discovery_books VALUES (?,?,?,?,?)', changed)
    if cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ignored_pairs'").fetchone():
        cx.execute("DELETE FROM discovery_candidates WHERE kind='merge' AND "
                   "(min(key,value),max(key,value)) IN (SELECT left_key,right_key FROM ignored_pairs)")
    return bootstrapped, len(removed)


def _reconcile(cx, original, names, owners):
    # Profile edits can resolve a suggestion without changing the scanned archive.
    stale = []
    for rowid, key, kind, value, proof in cx.execute(
            # Circle evidence belongs to the work even after its pen name resolves.
            "SELECT rowid,key,kind,value,evidence FROM discovery_candidates WHERE key<>'' AND kind<>'circle'"):
        if original.get(key[1:], key) != key:
            stale.append((rowid,))
        elif kind == 'merge':
            match = json.loads(proof)['match']
            if original.get(value[1:], value) != value or owners.get(_fold(match), set()) - {key} != {value}:
                stale.append((rowid,))
        elif kind == 'account' and key in owners.get(value, ()):
            stale.append((rowid,))
        elif kind in ('alias', 'rename', 'new_author') and _fold(value) in names.get(key, ()):
            stale.append((rowid,))
    cx.executemany('DELETE FROM discovery_candidates WHERE rowid=?', stale)


def discover(catalog, library, state, *, limit=3, guard=None, rescan=(), edits=None, pause=None, retry_only=False):
    """Scan new/changed books, or explicitly requested IDs. Keep only structured hints."""
    library = library.resolve()
    if state.is_symlink() or (state.exists() and any(state.samefile(other) for other in
                                                     (catalog, library / 'metadata.db'))):
        raise ValueError('Discovery requires a separate state database')
    if guard:
        guard()
    with read_only(catalog) as cx:
        data = {k: json.loads(v) for k, v in cx.execute('SELECT key, value FROM directory')}
    if edits and edits.is_file():
        if state.exists() and state.samefile(edits):
            raise ValueError('Discovery cannot write to manual edits')
        with read_only(edits) as cx:
            if cx.execute("SELECT 1 FROM sqlite_master WHERE name='edits'").fetchone():
                for key, aliases in cx.execute('SELECT key,aliases FROM edits WHERE aliases IS NOT NULL'):
                    if key in data['profiles']:
                        data['profiles'][key]['aliases'] = json.loads(aliases)
    inventory = _inventory(library)
    owners, names = _indexes(data)
    report = dict(checked=0, failed=0, candidates=0)
    if not state.exists():
        state.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(state, timeout=1)) as cx:
        if guard:
            guard()
        with cx:
            cx.execute('BEGIN IMMEDIATE')
            report['bootstrapped'], report['removed'] = _prepare(
                cx, inventory, data['books'], set(rescan), retry_only=retry_only)
            if not retry_only:
                _reconcile(cx, data['original'], names, owners)
        # Negative retry times are explicit admin rescans, reserved for daily processing.
        pending = cx.execute("SELECT book,fingerprint FROM discovery_books WHERE status IN ('queued','failed') "
                             "AND (? OR retry_after>=0) "
                             "AND retry_after<=? ORDER BY retry_after,book DESC LIMIT ?",
                             (not retry_only, int(time.time()), 101 if limit is None else max(0, limit))).fetchall()
        if limit is None:
            limit = 91 if len(pending) > 100 else 50 if len(pending) > 50 else 30
            pending = pending[:limit]
        for book, digest in pending:
            reason = pause and pause()
            if reason:
                report['paused'] = reason
                break
            if guard:
                guard()
            if book not in inventory or inventory[book][1] != digest:
                continue
            _, _, credits, path = inventory[book]
            report['checked'] += 1
            try:
                if path:
                    path = path.resolve()
                    if not path.is_relative_to(library) or not path.is_file():
                        raise ValueError('Missing or invalid archive')
                pages = _ocr(path) if path else {}
                status, retry = 'done', 0
            except _Busy as exc:
                report['checked'] -= 1
                report['paused'] = str(exc)
                break
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, zlib.error, EOFError,
                    subprocess.SubprocessError):
                pages = {}
                status, retry = 'failed', int(time.time()) + 86400
                report['failed'] += 1
            proposals = _candidates(credits, pages, data['original'], owners, names)
            if guard:
                guard()
            with cx:
                if not cx.execute("UPDATE discovery_books SET status=?,retry_after=? WHERE book=? AND "
                                  "fingerprint=? AND status IN ('queued','failed') AND retry_after<=?",
                                  (status, retry, book, digest, int(time.time()))).rowcount:
                    continue
                # Retain prior evidence if an explicit retry failed on the same archive.
                if status == 'done':
                    cx.execute('DELETE FROM discovery_candidates WHERE book=?', (book,))
                ignored = set()
                if cx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ignored_pairs'").fetchone():
                    ignored = set(cx.execute('SELECT left_key,right_key FROM ignored_pairs'))
                rows = [(book, key, kind, value, proof) for (key, kind, value), proof in proposals.items()
                        if kind != 'merge' or tuple(sorted((key, value))) not in ignored]
                report['candidates'] += cx.executemany(
                    'INSERT OR IGNORE INTO discovery_candidates VALUES (?,?,?,?,?)', rows).rowcount
        report['queued'] = cx.execute("SELECT count(*) FROM discovery_books WHERE status='queued'").fetchone()[0]
    return report
