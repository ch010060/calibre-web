"""Build private WebP creator banners offline from matching Calibre covers."""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps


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


def focus_y(cover):
    """Score broad contrast near the center, suppressing fine lettering and margins."""
    gray = cover.resize((48, 64)).convert('L').filter(ImageFilter.GaussianBlur(1))
    contrast = ImageChops.difference(gray, gray.filter(ImageFilter.GaussianBlur(4)))
    rows = list(contrast.crop((8, 0, 40, 64)).resize((1, 64), Image.Resampling.BOX).getdata())
    return max(range(12, 52), key=lambda i: sum(rows[i-9:i+9]) - abs(i - 23) * 2) / 64


def render_banner(images, mode, focus, mobile):
    width, height = (720, 540) if mobile else (1200, 300)
    size = width, height
    if images:
        wash = images[0].resize((5, 4)).filter(ImageFilter.GaussianBlur(1))
        art = wash.resize(size, Image.Resampling.BICUBIC)
    else:
        art = Image.new('RGB', size, '#343136')

    count = len(images)
    if mode == 'single' or count == 3:
        # The layout supplies the dark text scrim on the left (bottom on phones).
        if mobile:
            x, w, h = (-50, 547, 421) if count == 3 else (0, width, 421)
        else:
            x, w, h = (348, 624, height) if count == 3 else (372, 828, height)
        lead = images[0]
        span = min(1, h * lead.width / (w * lead.height))
        y = max(0, min(1, (focus - span / 2) / max(1 - span, 0.001)))
        cut = ImageOps.fit(lead, (w, h), centering=(0.5, y))
        mask = Image.new('L', (w, 1))
        mask.putdata([int(255 * min(1, 1 if mobile else i / (w * .3),
                                    (w - i) / (w * .3) if count == 3 else 1)) for i in range(w)])
        art.paste(cut, (x, 0), mask.resize(cut.size))

    if mode == 'collage':
        if count == 3:
            positions = (410, 481, 543) if mobile else (840, 934, 1016)
            center, h, w = (197, 256, 198) if mobile else (150, 234, 184)
            angles = (7, -6, -14)
        else:
            positions = (110, 366) if mobile else (645, 855)
            center, h, w = (221, 443, 245) if mobile else (150, 399, 191)
            angles = (9, 9)
        for i in reversed(range(count)):
            cover = images[i]
            leaf_width = max(1, min(w, round(h * cover.width / cover.height))) if count == 3 else w
            leaf = ImageOps.fit(cover, (leaf_width, h))
            leaf = ImageOps.expand(leaf, 2, 'white').convert('RGBA')
            rotated = leaf.rotate(angles[i], Image.Resampling.BICUBIC, expand=True)
            x = positions[i] - (rotated.width - leaf.width) // 2
            art.paste(rotated, (x, center - rotated.height // 2), rotated)
    output = BytesIO()
    art.save(output, 'WEBP', quality=82, method=3)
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


def banner_row(key, profile, books, library, choice, previous):
    requested, favorite = choice
    limit = 1 if requested in ('single', 'color') else 3

    def fingerprint(hashes):
        return hashlib.sha256(json.dumps(['D1', choice, hashes]).encode()).hexdigest()

    if previous:
        old, used = previous
        # Include skipped inputs so fixing a bad cover invalidates the cache. If the
        # previous selection was full, later works cannot affect that selection.
        hashes = []
        for identity, _ in cover_candidates(profile, books, library, favorite):
            hashes.append(identity)
            if len(used) == limit and str(identity[0]) == next(reversed(used)):
                break
        if fingerprint(hashes) == old:
            return None

    sources, images, hashes = {}, [], []
    for identity, raw in cover_candidates(profile, books, library, favorite):
        book, uuid, _ = identity
        hashes.append(identity)
        try:
            with Image.open(BytesIO(raw), formats=['JPEG', 'PNG', 'WEBP']) as cover:
                if cover.width * cover.height > 40000000 or min(cover.size) < 32:
                    continue
                cover.thumbnail((1200, 1600))
                images.append(ImageOps.exif_transpose(cover).convert('RGB'))
                sources[str(book)] = uuid
                if len(images) == limit:
                    break
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            continue
    mode = 'color' if requested == 'color' or not images else 'single' if len(images) == 1 else 'collage'
    focus = focus_y(images[0]) if len(images) in (1, 3) and mode != 'color' else None
    desktop = render_banner(images, mode, focus, False)
    mobile = render_banner(images, mode, focus, True)
    return key, fingerprint(hashes), json.dumps(sources), desktop, mobile, mode, requested, favorite


def build_creator_banners(catalog, library, output, edits=None):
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
        previous = {key: (digest, json.loads(sources)) for key, digest, sources in
                    cx.execute('SELECT key,fingerprint,sources FROM banners')}
        changes = []
        kept = 0
        for key, profile in data['profiles'].items():
            choice = choices.get(key, ('auto', None))
            native = profile.get('banner') and not profile.get('badge')
            if (key in manual or profile.get('skip_banner') or (native and choice[0] == 'auto')
                    or not any(b in books for b in profile['books'])):
                continue
            row = banner_row(key, profile, books, library, choice, previous.pop(key, None))
            if row:
                changes.append(row)
            else:
                kept += 1
        # Publish all replacements and retire stale entries in one short transaction.
        cx.executemany('INSERT OR REPLACE INTO banners VALUES (?,?,?,?,?,?,?,?)', changes)
        cx.executemany('DELETE FROM banners WHERE key=?', ((k,) for k in previous))
    return dict(written=len(changes), unchanged=kept, removed=len(previous))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', required=True, type=Path)
    parser.add_argument('--library', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--edits', type=Path)
    print(json.dumps(build_creator_banners(**vars(parser.parse_args()))))
