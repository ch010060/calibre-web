"""Opt-in daily additions. Existing books, including manually reviewed ones, are not rescored."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import time

if __package__:
    from . import local_tags_batch as batch, local_tags_plan, local_tags_stage
else:
    import local_tags_batch as batch
    import local_tags_plan
    import local_tags_stage


def additions(library, baseline, batches):
    done = set()
    for path in (baseline, *batches.glob('*/committed.jsonl')):
        with path.open(encoding='utf8') as stream:
            for line in stream:
                item = json.loads(line)
                done.add((item['book_id'], item['book_uuid']))
    if not done:
        raise ValueError('An initial verified batch is required')
    return [book for book in batch.books(library) if book[:2] not in done]


def daily(args):
    batches = args.output / 'daily'
    queue = additions(args.library, args.baseline, batches)
    result = dict(new=len(queue), applied=False)
    if not queue or not args.apply:
        return result
    batches.mkdir(mode=0o700, exist_ok=True)
    (args.output / 'raw').mkdir(mode=0o700, exist_ok=True)
    args.ids = [book[0] for book in queue]
    stats = batch.run(args)
    ready = stats['ready']
    if ready:
        folder = batches / str(time.time_ns())
        local_tags_plan.write_plan(args.library, args.output, args.policy, folder, ready)
        plan = folder / 'plan.jsonl'
        result.update(local_tags_stage.stage_batch(args.app, args.library, plan=plan, apply=folder/'backup'))
        plan.rename(folder/'committed.jsonl')
    result['failed'] = stats['failed']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('library', 'model', 'policy', 'baseline', 'output', 'app'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--threads', type=int, choices=range(1, 9), default=3)
    parser.add_argument('--apply', action='store_true', help='Infer additions, back up and commit')
    args = parser.parse_args()
    args.library = args.library.resolve(strict=True)
    args.output = args.output.resolve(strict=True)
    if args.output.is_relative_to(args.library.parent):
        parser.error('Keep output outside the library')
    os.umask(0o077)
    with (args.output / 'run.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = daily(args)
    print(json.dumps(result))
    return int(bool(result.get('failed')))


if __name__ == '__main__':
    raise SystemExit(main())
