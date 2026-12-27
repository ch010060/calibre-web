"""Build private WebP creator banners offline from matching Calibre covers."""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

if __package__:
    from .creator_composition import compose, cover_score
    from .creator_vision import analyze, prune_vision
else:
    from creator_composition import compose, cover_score
    from creator_vision import analyze, prune_vision


def read_only(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True))


def banner_settings(path):
    manual, choices = set(), {}
    if path.is_file():
        with read_only(path) as cx:
            tables = {name for name, in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'edits' in tables:
                manual.update(k for k, in cx.execute('SELECT key FROM edits WHERE banner IS NOT NULL'))
            if 'banner_choices' in tables:
                for key, mode, book in cx.execute('SELECT key, mode, book_id FROM banner_choices'):
                    if key in manual:
                        continue
                    if mode not in ('auto', 'single', 'collage', 'color'):
                        raise ValueError('Unknown banner choice')
                    choices[key] = (mode, book or None)
    return manual, choices


def cover_bytes(library, folder):
    if not folder:
        return None
    path = (library / folder / 'cover.jpg').resolve()
    if not path.is_relative_to(library) or not path.is_file():
        return None
    with path.open('rb') as src:
        raw = src.read(16 * 1024 * 1024 + 1)
    if len(raw) <= 16 * 1024 * 1024:
        return raw


def palette(image, mobile):
    wash = (image.resize((5, 4)).filter(ImageFilter.GaussianBlur(1)) if image
            else Image.new('RGB', (1, 1), '#343136'))
    output = BytesIO()
    wash.resize((900, 536) if mobile else (1800, 504), Image.Resampling.BICUBIC).save(output, 'WEBP')
    return output.getvalue()


def cover_candidates(profile, books, library, favorite):
    seen = set()
    for book in sorted(profile['books'], key=lambda b: b != favorite):
        if book not in books:
            continue
        uuid, folder = books[book]
        raw = cover_bytes(library, folder)
        if not raw:
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        yield (book, uuid, digest), raw


def banner_row(key, fingerprint, candidates, library, books, choice, boxes, rendered, last):
    requested, favorite = choice
    limit = 1 if requested in ('single', 'color') else 3
    best = []
    for book, uuid, digest in candidates:
        raw = cover_bytes(library, books[book][1])
        if not raw or hashlib.sha256(raw).hexdigest() != digest:
            raise RuntimeError('Cover changed during banner generation')
        try:
            with Image.open(BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP']) as cover:
                if cover.width * cover.height > 40000000 or min(cover.size) < 32:
                    continue
                image = ImageOps.exif_transpose(cover).convert('RGB')
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            continue
        if digest not in boxes:
            raise RuntimeError('Vision returned no result for a readable cover')
        score = cover_score(image, boxes[digest])
        best.append(((book != favorite, -score, book), book, uuid, digest, image))
        best.sort(key=lambda item: item[0])
        del best[limit:]
    sources = {str(b): u for _, b, u, _, _ in best}
    if requested == 'color' or not best:
        mode = 'color'
    elif requested == 'collage':
        mode = 'collage'
    else:
        mode = 'single' if len(best) == 1 else 'hybrid'
    signature = mode, tuple(item[3] for item in best)
    # New candidates require ranking, but only a new winning set requires pixels.
    winner = hashlib.sha256(json.dumps(['D2', signature, sources, choice]).encode()).hexdigest()
    fingerprint += ':' + winner
    if winner == last:
        return fingerprint, key
    if signature not in rendered:
        images = [item[4] for item in best]
        if mode == 'color':
            pair = tuple(palette(images[0] if images else None, mobile) for mobile in (False, True))
        else:
            layout = 'B' if mode == 'collage' else 'D'
            pair = tuple(compose(images, boxes[best[0][3]], layout, mobile) for mobile in (False, True))
        rendered[signature] = pair
    return key, fingerprint, json.dumps(sources), *rendered[signature], mode, requested, favorite


def build_creator_banners(catalog, library, output, edits=None, *, regenerate=(), cleanup=True, guard=None):
    library = library.resolve()
    if edits is None:
        edits = (catalog.with_name('creators.edits.db') if catalog.name == 'creators.v2.db'
                 else catalog.with_suffix('.edits.db'))
    if output.resolve() in (catalog.resolve(), edits.resolve(), library / 'metadata.db'):
        raise ValueError('Banner output must be separate from input databases')
    with read_only(catalog) as cx:
        data = {k: json.loads(v) for k, v in cx.execute("SELECT key,value FROM directory WHERE key IN ('profiles','books')")}
    with read_only(library / 'metadata.db') as cx:
        books = {b: (uid, path if has_cover else None)
                 for b, uid, path, has_cover in cx.execute('SELECT id,uuid,path,has_cover FROM books')
                 if uid and data['books'].get(str(b), {}).get('uuid') == uid}
    manual, choices = banner_settings(edits)
    if not output.exists():
        output.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(output)) as cx, cx:
        cx.execute('CREATE TABLE IF NOT EXISTS banners(key TEXT PRIMARY KEY, fingerprint TEXT, sources TEXT, '
                   'desktop BLOB, mobile BLOB, mode TEXT, requested_mode TEXT, requested_book INTEGER)')
        previous = dict(cx.execute('SELECT key,fingerprint FROM banners'))
        pending, paths = [], {}
        live = set()
        kept = 0
        for index, (key, profile) in enumerate(data['profiles'].items()):
            if guard and index % 32 == 0:
                guard()
            choice = choices.get(key, ('auto', None))
            native = profile.get('banner') and not profile.get('badge')
            if (key in manual or profile.get('skip_banner') or (native and choice[0] == 'auto')
                    or not any(b in books for b in profile['books'])):
                continue
            candidates = [identity for identity, _ in cover_candidates(profile, books, library, choice[1])]
            live.update(digest for _, _, digest in candidates)
            fingerprint = hashlib.sha256(json.dumps(['D2', choice, candidates]).encode()).hexdigest()
            old, _, last = previous.pop(key, '').partition(':')
            if key in regenerate:
                old = last = ''
            if old == fingerprint:
                kept += 1
                continue
            pending.append((key, fingerprint, candidates, choice, last))
            for book, _, digest in candidates:
                path = (library / books[book][1] / 'cover.jpg').resolve()
                if not path.is_relative_to(library):
                    raise ValueError('Cover outside the library')
                paths[digest] = path
        boxes, rendered = {}, {}
        items = list(paths.items())
        for pos in range(0, len(items), 200):
            if guard:
                guard()
            boxes.update(analyze(dict(items[pos:pos + 200]), output))
        changes, refreshed = [], []
        repeated = 0
        for key, digest, candidates, choice, last in pending:
            if guard:
                guard()
            row = banner_row(key, digest, candidates, library, books, choice, boxes, rendered, last)
            if len(row) == 2:
                refreshed.append(row)
            else:
                changes.append(row)
                if last and cx.execute('SELECT 1 FROM banners WHERE key=? AND desktop=? AND mobile=?',
                                       (key, row[3], row[4])).fetchone():
                    repeated += 1
        # Publish all replacements and retire stale entries in one short transaction.
        if guard:
            guard()
        cx.executemany('INSERT OR REPLACE INTO banners VALUES (?,?,?,?,?,?,?,?)', changes)
        cx.executemany('UPDATE banners SET fingerprint=? WHERE key=?', refreshed)
        if cleanup:
            cx.executemany('DELETE FROM banners WHERE key=?', ((k,) for k in previous))
            prune_vision(cx, live)
    result = dict(written=len(changes), unchanged=kept + len(refreshed), removed=len(previous) if cleanup else 0)
    if repeated:
        result['repeated'] = repeated
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', required=True, type=Path)
    parser.add_argument('--library', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--edits', type=Path)
    print(json.dumps(build_creator_banners(**vars(parser.parse_args()))))
