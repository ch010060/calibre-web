"""Build private, responsive creator backdrops offline. No network or library writes."""
import argparse
import hashlib
import json
import re
import sqlite3
import zipfile
import zlib
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat

try:
    import pillow_avif  # noqa: F401 - registers AVIF on Pillow 10
except ImportError:
    pass

if __package__:
    from .creator_banners import banner_settings, cover_bytes, read_only
    from .creator_composition import cover_score, crop_center
    from .creator_vision import analyze, prune_vision
else:
    from creator_banners import banner_settings, cover_bytes, read_only
    from creator_composition import cover_score, crop_center
    from creator_vision import analyze, prune_vision

SIZES = ((1920, 1080), (1280, 960), (900, 900))
# Only inspect front matter on explicitly classified reference or non-H books.
FRONT_TAGS = ('其他:畫集', '原畫集', '分類:無h', '分類:公式書迷手冊', '分類:視覺指南', '分類:設定資料集',
              '分類:書迷手冊', '分類:繪畫技法')
LIMIT = 16 * 1024 * 1024
Image.init()
FORMATS = [fmt for fmt in ('JPEG', 'PNG', 'WEBP', 'GIF', 'AVIF') if fmt in Image.OPEN]


def fingerprint(value):
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def read_art(raw):
    try:
        with Image.open(BytesIO(raw), formats=FORMATS) as image:
            if min(image.size) >= 32 and image.width * image.height <= 40000000:
                return ImageOps.exif_transpose(image).convert('RGB')
    except (SyntaxError, OSError, ValueError, Image.DecompressionBombError):
        pass


def eligible_fronts(cx, library):
    rows = cx.execute(
        'SELECT b.id, b.path, d.name FROM books b JOIN data d ON b.id=d.book '
        "WHERE d.format='CBZ' AND b.id NOT IN (SELECT l.book FROM books_tags_link l "
        "JOIN tags t ON t.id=l.tag WHERE t.name IN ('其他:無修正','下着','R18','R-18','18禁','NSFW') "
        "OR t.name LIKE '女性:%' OR t.name LIKE '男性:%' OR t.name LIKE '混合:%' "
        "OR t.name LIKE '%成人%' OR t.name LIKE '%無修正%' OR t.name LIKE '%R-18%') "
        'AND b.id IN (SELECT l.book FROM books_tags_link l '
        'JOIN tags t ON t.id=l.tag WHERE t.name IN ('
        + ','.join('?' for _ in FRONT_TAGS) + '))', FRONT_TAGS)
    result = {}
    for book, folder, name in rows:
        path = (library / folder / (name + '.cbz')).resolve()
        if path.is_relative_to(library) and path.is_file():
            result[book] = path
    return result


def front_art(path, cover):
    """Read at most two pages after the cover. Never extract archive paths."""
    reference = read_art(cover) if cover else None
    if reference:
        reference = reference.resize((64, 64), Image.Resampling.BOX)
    try:
        with zipfile.ZipFile(path) as cbz:
            pages = sorted((f for f in cbz.infolist() if f.filename.lower().endswith(
                ('.jpg', '.jpeg', '.webp', '.png', '.avif')) and not f.filename.startswith('__MACOSX/')),
                key=lambda f: [int(x) if x.isdigit() else x.lower() for x in re.split(r'(\d+)', f.filename)])
            for page in pages[1:3]:
                if page.file_size > LIMIT or page.flag_bits & 1:
                    continue
                with cbz.open(page) as src:
                    raw = src.read(LIMIT + 1)
                image = read_art(raw) if len(raw) <= LIMIT else None
                if image is None or min(image.size) < 640:
                    continue
                thumb = image.resize((64, 64), Image.Resampling.BOX)
                if ImageStat.Stat(thumb.convert('HSV')).mean[1] < 28:
                    continue
                # The second page is often the same cover with a different codec.
                if reference and max(ImageStat.Stat(ImageChops.difference(thumb, reference)).mean) < 16:
                    continue
                yield ('spread' if image.width > image.height else 'title'), raw
    except (zipfile.BadZipFile, NotImplementedError, EOFError, OSError, zlib.error, ValueError):
        return


def render(image, boxes, mode, size, shift=False):
    """Keep a clear subject on the right, with a soft extension behind the byline."""
    w, h = size
    if image is None:
        art = Image.new('RGB', size, '#222736')
    else:
        wash = ImageOps.fit(image, (48, 32)).filter(ImageFilter.GaussianBlur(5))
        art = wash.resize(size, Image.Resampling.BICUBIC)
        if mode == 'native' and image.width > 1.8 * image.height:
            # A fill crop would throw away either end of an ultrawide native banner.
            height = max(round(h * .75), round(image.height * w / image.width))
            cut = ImageOps.fit(image, (w, height), Image.Resampling.LANCZOS, centering=(.82, .5))
            mask = Image.new('L', (1, height))
            mask.putdata([round(255 * min(1, (height - i) / (.23 * height))) for i in range(height)])
            art.paste(cut, (0, 0), mask.resize(cut.size))
        elif mode != 'color':
            mobile = w == h
            width = w if mobile or image.width >= image.height else round(w * .68)
            span = h * image.width / (width * image.height)
            center = crop_center(boxes, span)
            anchor = (center - span / 2) / (1 - span) if span < 1 else .5
            x, _, _, _ = max(boxes['faces'] or boxes['rects'], key=lambda box: box[2] * box[3],
                             default=(.5, .5, 1, 1))
            horizontal = (x * span - (.59 if mobile else .72)) / (span - 1) if span > 1 else .5
            cut = ImageOps.fit(image, (width, h), centering=(max(0, min(1, horizontal)), anchor))
            if width == w and not shift:
                art = cut
            else:
                left = min(w - width, max(0, round(w * .74 - width * x)))
                if shift:
                    left = round(w * (.22 if mobile else .45))
                mask = Image.new('L', (width, 1))
                mask.putdata([round(255 * min(1, i / (.26 * width),
                                              (width - i) / (.18 * width) if left + width < w else 1))
                              for i in range(width)])
                art.paste(cut, (left, 0), mask.resize(cut.size))
    buf = BytesIO()
    art.save(buf, 'WEBP', quality=85, method=2)
    return buf.getvalue()


def vision_boxes(paths, output, banners, *, guard=None):
    boxes = {}
    if banners.is_file():
        with read_only(banners) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='vision_v2'").fetchone():
                boxes.update((k, json.loads(v)) for k, v in db.execute('SELECT * FROM vision_v2') if k in paths)
    missing = [(digest, path) for digest, path in paths.items() if digest not in boxes]
    for i in range(0, len(missing), 100):
        if guard:
            guard()
        boxes.update(analyze(dict(missing[i:i + 100]), output))
    return boxes


def choose(candidates, favorite, paths, boxes, scores, lead):
    ranked = []
    for book, digest, mode in candidates:
        if digest not in scores:
            raw = paths[digest].read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise RuntimeError('Image changed during background selection')
            image = read_art(raw)
            if image and digest not in boxes:
                raise RuntimeError('Vision returned no data for a readable image')
            shift = False
            if image and image.width < image.height:
                # Anime profiles often evade face detection. Keep a left-heavy subject
                # clear of the byline when its opposite side is predominantly light.
                tones = image.convert('L').resize((2, 3), Image.Resampling.BOX)
                faces = boxes[digest]['faces']
                shift = (max(x for x, *_ in faces) < .38 if faces else
                         tones.getpixel((1, 1)) > max(185, tones.getpixel((0, 1)) + 35))
            scores[digest] = (cover_score(image, boxes[digest]) if image else None, shift)
        score, _ = scores[digest]
        if score is None:
            continue
        if mode in ('spread', 'title') and (score < 1.1 or len(boxes[digest]['text']) > 5):
            continue
        # Prefer continuity with the existing banner if cover quality is comparable.
        if book == lead:
            score += .23
        score += {'spread': .12, 'title': .03}.get(mode, 0)
        ranked.append(((book == favorite, score, mode != 'cover'), book, digest, mode))
    if ranked:
        return max(ranked, key=lambda item: item[0])[1:]
    return None, None, 'color'


def build_creator_backdrops(catalog, library, output, edits=None, banners=None, *, regenerate=(), cleanup=True,
                            guard=None):
    library = library.resolve()
    stem = catalog.with_name('creators.db') if catalog.name == 'creators.v2.db' else catalog
    edits = edits or stem.with_suffix('.edits.db')
    banners = banners or stem.with_suffix('.banners.db')
    if output.resolve() in (catalog.resolve(), edits.resolve(), banners.resolve(), library / 'metadata.db'):
        raise ValueError('Backdrop output must be separate from input databases')
    with read_only(library / 'metadata.db') as db:
        books = {b: (uid, folder if cover else None) for b, uid, folder, cover in
                 db.execute('SELECT id,uuid,path,has_cover FROM books') if uid}
        fronts = eligible_fronts(db, library)
    manual, choices = banner_settings(edits)
    leads = {}
    if banners.is_file():
        with read_only(banners) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='banners'").fetchone():
                for key, sources in db.execute('SELECT key,sources FROM banners'):
                    for book, uid in json.loads(sources).items():
                        if int(book) in books and books[int(book)][0] == uid:
                            leads[key] = int(book)
                        break
    if not output.exists():
        output.touch(mode=0o600, exist_ok=False)
    with read_only(catalog) as cx, closing(sqlite3.connect(output)) as out, out, \
            TemporaryDirectory(dir=output.parent) as tmp:
        data = {k: json.loads(v) for k, v in cx.execute("SELECT key,value FROM directory WHERE key IN ('profiles','books')")}
        out.execute('CREATE TABLE IF NOT EXISTS backdrops(key TEXT PRIMARY KEY, fingerprint TEXT, sources TEXT, '
                    'desktop BLOB, tablet BLOB, mobile BLOB, mode TEXT, requested_mode TEXT, requested_book INTEGER, native TEXT)')
        previous = dict(out.execute('SELECT key,fingerprint FROM backdrops'))
        # Keep every candidate's digest, including unselected CBZ pages. Unchanged
        # profiles can then protect shared geometry without reopening archives.
        out.execute('CREATE TABLE IF NOT EXISTS vision_sources(key TEXT PRIMARY KEY, digests TEXT NOT NULL)')
        references = dict(out.execute('SELECT key,digests FROM vision_sources'))
        live = set()
        plans, paths, covers, pages = [], {}, {}, {}
        kept = 0

        def stage(raw):
            digest = hashlib.sha256(raw).hexdigest()
            if digest not in paths:
                paths[digest] = Path(tmp) / digest
                paths[digest].write_bytes(raw)
            return digest

        for index, (key, row) in enumerate(data['profiles'].items()):
            if guard and index % 32 == 0:
                guard()
            choice = choices.get(key, ('auto', None))
            requested, favorite = choice
            if key in manual or row.get('skip_banner') or requested == 'collage':
                continue
            ids = [b for b in row['books'] if b in books and books[b][0] == data['books'].get(str(b), {}).get('uuid')]
            if not ids:
                continue
            native = row.get('banner') if requested == 'auto' and not row.get('badge') and not favorite else None
            if native:
                photo = cx.execute('SELECT image FROM photos WHERE hash=?', (native,)).fetchone()
                raw = photo and photo[0]
                if not raw or len(raw) > LIMIT:
                    native = None
            inputs, candidates = [], []
            if native:
                inputs.append([native, hashlib.sha256(raw).hexdigest()])
            else:
                for book in sorted(ids):
                    uid, folder = books[book]
                    if book not in covers:
                        blob = cover_bytes(library, folder)
                        covers[book] = hashlib.sha256(blob).hexdigest() if blob else None
                    digest = covers[book]
                    stamp = None
                    if book in fronts and requested == 'auto' and not favorite:
                        stat = fronts[book].stat()
                        stamp = stat.st_size, stat.st_mtime_ns, 'AVIF' in Image.OPEN
                    inputs.append([book, uid, digest, stamp])
            # A banner helps choose a new backdrop. Reordering its collage alone
            # must not invalidate an existing panorama with unchanged source art.
            signature = fingerprint(['D2.2', choice, inputs])
            old, _, winner = previous.pop(key, '').partition(':')
            if key in regenerate:
                old = winner = ''
            if old == signature and key in references:
                live.update(json.loads(references[key]))
                kept += 1
                continue
            if native:
                candidates.append((None, stage(raw), 'native'))
            else:
                for book, uid, digest, stamp in inputs:
                    if digest:
                        paths[digest] = (library / books[book][1] / 'cover.jpg').resolve()
                        if not paths[digest].is_relative_to(library):
                            raise ValueError('Cover outside library')
                        candidates.append((book, digest, 'cover'))
                    if stamp:
                        if book not in pages:
                            cover = cover_bytes(library, books[book][1])
                            pages[book] = [(book, stage(raw), fmt) for fmt, raw in front_art(fronts[book], cover)]
                        candidates.extend(pages[book])
            plans.append((key, choice, signature, winner, candidates, native))

        boxes = vision_boxes(paths, output, banners, guard=guard) if paths else {}
        scores, rendered = {}, {}
        written = 0
        repeated = 0
        for key, choice, signature, old, candidates, native in plans:
            if guard:
                guard()
            book, digest, mode = choose(candidates, choice[1], paths, boxes, scores, leads.get(key))
            digests = sorted({d for _, d, _ in candidates})
            live.update(digests)
            out.execute('INSERT OR REPLACE INTO vision_sources VALUES (?,?)', (key, json.dumps(digests)))
            if choice[0] == 'color':
                mode = 'color'
            sources = {str(book): books[book][0]} if book else {}
            native = native if mode == 'native' else None
            shift = bool(digest and scores[digest][1] and mode != 'color')
            winner = fingerprint(['D2.2' if native or shift else 'D2.1', digest, mode, sources, choice, native])
            token = signature + ':' + winner
            if winner == old:
                kept += 1
                out.execute('UPDATE backdrops SET fingerprint=? WHERE key=?', (token, key))
                continue
            pair = digest, mode
            if pair in rendered:
                pics = out.execute('SELECT desktop, tablet, mobile FROM backdrops WHERE key=?', (rendered[pair],)).fetchone()
            else:
                image = None
                if digest:
                    raw = paths[digest].read_bytes()
                    if hashlib.sha256(raw).hexdigest() != digest:
                        raise RuntimeError('Image changed during backdrop rendering')
                    image = read_art(raw)
                pics = [render(image, boxes.get(digest), mode, size, shift) for size in SIZES]
                rendered[pair] = key
            if old and out.execute('SELECT 1 FROM backdrops WHERE key=? AND desktop=? AND tablet=? AND mobile=?',
                                   (key, *pics)).fetchone():
                repeated += 1
            out.execute('INSERT OR REPLACE INTO backdrops VALUES (?,?,?,?,?,?,?,?,?,?)',
                        (key, token, json.dumps(sources), *pics, mode, *choice, native))
            written += 1
        if guard:
            guard()
        if cleanup:
            out.executemany('DELETE FROM backdrops WHERE key=?', ((k,) for k in previous))
            out.execute('DELETE FROM vision_sources WHERE key NOT IN (SELECT key FROM backdrops)')
            prune_vision(out, live)
    result = dict(written=written, unchanged=kept, removed=len(previous) if cleanup else 0)
    if repeated:
        result['repeated'] = repeated
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('catalog', 'library', 'output', 'edits', 'banners'):
        parser.add_argument('--' + arg, required=arg in ('catalog', 'library', 'output'), type=Path)
    print(json.dumps(build_creator_backdrops(**vars(parser.parse_args()))))
