"""Turn immutable WD checkpoints into a private audit and an insert-only JSONL plan."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

if __package__:
    from . import local_tags_batch as batch, local_tags_policy as policy
else:
    import local_tags_batch as batch
    import local_tags_policy as policy


def write_plan(library, output, rules, folder, ids=None):
    config = json.loads(rules.read_bytes())
    if (config['model_sha256'], config['labels_sha256'], config['width']) != (batch.MODEL, batch.LABELS, batch.WIDTH):
        raise ValueError('Policy does not match model')
    queue = batch.books(library)
    if ids is not None:
        queue = [book for book in queue if book[0] in ids]
        if len(queue) != len(set(ids)):
            raise ValueError('Book list changed')
    manual = defaultdict(set)
    with closing(sqlite3.connect(library.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        catalog = dict(db.execute('SELECT id, name FROM tags ORDER BY id'))
        for bid, name in db.execute('SELECT l.book, t.name FROM books_tags_link l JOIN tags t ON l.tag=t.id'):
            manual[bid].add(name)
    folder.mkdir(mode=0o700)
    counts = Counter(books=len(queue), pages=0)
    with (folder/'audit.jsonl').open('x', encoding='utf8') as audit, \
            (folder/'plan.partial').open('x', encoding='utf8') as plan:
        for book in queue:
            _, identity = batch.revision(library.parent, book)
            path = batch.checkpoint(output, identity)
            raw, pages = batch.read_result(path, identity)
            rows = policy.score(raw, config, catalog, manual[book[0]])
            counts['pages'] += len(pages)
            counts.update(row['state'] for row in rows)
            selected = [r for r in rows if r['state'] in ('accepted', 'pending')]
            if len({r['tag_id'] for r in selected}) != len(selected):
                raise ValueError(f'Duplicate tag for book {book[0]}')
            detail = dict(identity, pages=pages, sha256=batch.digest(path), candidates=rows)
            print(json.dumps(detail, ensure_ascii=False), file=audit)
            tags = [{k: r[k] for k in ('tag_id', 'tag_name', 'state')} for r in selected]
            print(json.dumps(dict(identity, manual=sorted(manual[book[0]]), tags=tags), ensure_ascii=False), file=plan)
    (folder/'plan.partial').rename(folder/'plan.jsonl')
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('library', 'output', 'policy', 'folder'):
        parser.add_argument('--' + arg, required=True, type=Path)
    parser.add_argument('--ids', type=int, nargs='+')
    args = parser.parse_args()
    os.umask(0o077)
    library = args.library.resolve(strict=True)
    if args.folder.resolve().is_relative_to(library.parent):
        parser.error('Write the report outside the library')
    print(json.dumps(write_plan(library, args.output, args.policy, args.folder, args.ids)))


if __name__ == '__main__':
    main()
