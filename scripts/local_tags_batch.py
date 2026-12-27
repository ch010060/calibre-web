"""Offline WD ViT v3 inference. One immutable checkpoint per CBZ revision."""
import argparse
from contextlib import closing
import fcntl
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
from zipfile import ZipFile

MODEL = '35f23693620b668f4d53fd3c62bf65e40af739bc52c7eb0fbc49258b58d065b6'
LABELS = '298633d94d0031d2081c0893f29c82eab7f0df00b08483ba8f29d1e979441217'
WIDTH = 10861
VERSION = 1


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def sample_pages(n):
    if n <= 2:
        return list(range(1, n + 1))
    if n <= 34:
        return list(range(2, n))
    pages = sorted({round((n - 1) * r) for r in (.19, .39, .61, .81)})
    while len(pages) < 32:
        # Only the midpoint(s) of each gap can maximize distance to a selected page.
        ends = [-1, *sorted(pages), n]
        choices = {p for a, b in zip(ends, ends[1:]) for p in ((a+b)//2, (a+b+1)//2)
                   if 0 < p < n-1 and p not in pages}
        pages.append(max(choices, key=lambda j: (min(abs(j-x) for x in ends), -abs(j-(n-1)/2), -j)))
    return sorted(j+1 for j in pages)


def images(archive):
    names = [n for n in archive.namelist() if re.search(r'\.(avif|webp|jpe?g|png|bmp|gif)$', n, re.I)
             and not n.startswith('__') and not os.path.basename(n).startswith('.')]
    if not names or len(set(names)) != len(names):
        raise ValueError('Missing or duplicate image names')
    return sorted(names, key=lambda n: [int(k) if k.isdigit() else k.lower() for k in re.split(r'(\d+)', n)])


def books(library):
    with closing(sqlite3.connect(library.as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute("""SELECT b.id, b.uuid, b.path, d.name FROM books b JOIN data d
                             ON b.id=d.book WHERE d.format='CBZ' ORDER BY b.id""").fetchall()


def revision(root, book):
    bid, uuid, folder, name = book
    path = (root / folder / (name + '.cbz')).resolve(strict=True)
    if not uuid or not path.is_relative_to(root) or not path.is_file():
        raise ValueError('Invalid book identity or archive path')
    st = path.stat()
    return path, dict(book_id=bid, book_uuid=uuid, mt=st.st_mtime_ns, size=st.st_size, ctime=st.st_ctime_ns,
                      inode=st.st_ino, model=MODEL, labels=LABELS, version=VERSION)


def checkpoint(folder, identity):
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return folder / 'raw' / f"{identity['book_id']}-{key}.npz"


def read_result(path, identity):
    import numpy as np
    with np.load(path, allow_pickle=False) as data:
        raw, pages = data['raw'], data['pages'].tolist()
        if (json.loads(str(data['identity'])) != identity or pages != sample_pages(int(data['count']))
                or not pages or raw.shape != (len(pages), WIDTH) or raw.dtype != np.float32
                or not np.isfinite(raw).all() or raw.min() < 0 or raw.max() > 1):
            raise ValueError('Invalid checkpoint')
        return raw, pages


def session(model, threads):
    import onnxruntime as ort
    if digest(model) != MODEL or digest(model.with_name('selected_tags.csv')) != LABELS:
        raise ValueError('Unexpected WD model or label order')
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = threads
    opt.inter_op_num_threads = 1
    opt.add_session_config_entry('session.intra_op.allow_spinning', '0')
    return ort.InferenceSession(str(model), opt, providers=['CPUExecutionProvider'])


def infer(net, path):
    import numpy as np
    from PIL import Image, ImageOps
    name = net.get_inputs()[0].name
    rows = []
    with ZipFile(path) as z:
        names = images(z)
        pages = sample_pages(len(names))
        for page in pages:
            member = z.getinfo(names[page-1])
            if member.file_size > 128 * 1024**2:
                raise ValueError('Oversized archive member')
            with Image.open(BytesIO(z.read(member))) as im:
                im.thumbnail((448, 448))
                rgb = ImageOps.pad(im.convert('RGB'), (448, 448), color='white')
            arr = np.array(rgb)[:, :, ::-1].astype('float32')
            rows.append(net.run(None, {name: arr[None]})[0][0])
    return dict(raw=np.stack(rows), pages=pages, count=len(names))


def run(args, *, pause=None, on_infer=None):
    root = args.library.parent
    queue = books(args.library)
    if args.ids:
        queue = [row for row in queue if row[0] in args.ids]
        if len(queue) != len(set(args.ids)):
            raise ValueError('Unknown CBZ ID')
    net = None
    ready = []
    counts = dict(total=len(queue), generated=0, reused=0, failed=0, pages=0)
    start = time.monotonic()
    for index, book in enumerate(queue, 1):
        reason = pause and pause()
        if reason:
            counts.update(paused=reason, pending=[row[0] for row in queue[index-1:]])
            break
        try:
            path, identity = revision(root, book)
            dest = checkpoint(args.output, identity)
        except (OSError, ValueError) as exc:
            counts['failed'] += 1
            print(json.dumps(dict(error=type(exc).__name__, book_id=book[0])), flush=True)
            continue
        cached = dest.exists()
        if not cached:
            import numpy as np
            import psutil
            if pause and psutil.virtual_memory().available < 1100 * 1024**2:
                counts.update(paused='memory', pending=[row[0] for row in queue[index-1:]])
                break
            if net is None:
                net = session(args.model, args.threads)
        try:
            if cached:
                _, pages = read_result(dest, identity)
                counts['reused'] += 1
            else:
                if shutil.disk_usage(args.output).free < 2 * 1024**3:
                    raise SystemExit('Insufficient disk space')
                while not pause and psutil.virtual_memory().available < 1100 * 1024**2:
                    time.sleep(5)
                if on_infer:
                    on_infer(book[0])
                data = infer(net, path)
                if revision(root, book) != (path, identity):
                    raise ValueError('Source changed during inference')
                tmp = dest.with_suffix('.partial')
                with tmp.open('wb') as stream:
                    np.savez(stream, identity=json.dumps(identity, sort_keys=True), **data)
                _, pages = read_result(tmp, identity)
                os.replace(tmp, dest)
                counts['generated'] += 1
            counts['pages'] += len(pages)
            ready.append(book[0])
        except Exception as exc:
            counts['failed'] += 1
            print(json.dumps(dict(error=type(exc).__name__, book_id=book[0])), flush=True)
        if index == 1 or index % 10 == 0 or index == len(queue):
            print(json.dumps(dict(counts, finished=index, seconds=round(time.monotonic()-start, 2))), flush=True)
    return dict(counts, ready=ready)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', type=Path, required=True, help='Calibre metadata.db')
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--ids', type=int, nargs='+')
    parser.add_argument('--threads', type=int, choices=range(1, 9), default=3)
    args = parser.parse_args()
    os.umask(0o077)
    args.library = args.library.resolve(strict=True)
    args.model = args.model.absolute()
    args.output = args.output.resolve()
    if args.output.is_relative_to(args.library.parent):
        parser.error('Keep inference output outside the library')
    (args.output / 'raw').mkdir(parents=True, exist_ok=True)
    with (args.output / 'run.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return int(bool(run(args)['failed']))


if __name__ == '__main__':
    raise SystemExit(main())
