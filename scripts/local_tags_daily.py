"""Opt-in daily additions. Existing books, including manually reviewed ones, are not rescored."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import time

if __package__:
    from .volume_identity import file_revision
    from . import intake_status, local_tags_batch as batch, local_tags_plan, local_tags_stage, maintenance_events
else:
    from volume_identity import file_revision
    import intake_status
    import local_tags_batch as batch
    import local_tags_plan
    import local_tags_stage
    import maintenance_events


def _committed(baseline, batches):
    done = {}
    for path in (baseline, *sorted(batches.glob('*/committed.jsonl'))):
        with path.open(encoding='utf8') as stream:
            for line in stream:
                item = json.loads(line)
                done[item['book_id'], item['book_uuid']] = item
    if not done:
        raise ValueError('An initial verified batch is required')
    return done


def additions(library, baseline, batches):
    done = _committed(baseline, batches)
    return [book for book in batch.books(library) if book[:2] not in done]


def _intake(args):
    app = args.app.resolve()
    path = app.with_name('.' + app.name + '.intake.db')
    if not path.exists() and not path.is_symlink():
        return None  # Standalone installations without the web maintenance worker.
    with closing(local_tags_stage._open(app)) as db:
        uid, directory, enabled = db.execute(
            'SELECT config_calibre_uuid,config_calibre_dir,schedule_auto_maintenance FROM settings').fetchone()
    with closing(local_tags_stage._open(args.library)) as db:
        if (Path(directory).resolve() / 'metadata.db' != args.library.resolve() or not uid
                or db.execute('SELECT uuid FROM library_id').fetchall() != [(uid,)]):
            raise ValueError('Intake library mismatch')
    if enabled:
        return path, uid


def _store(args):
    # Reload after the lock. The web worker may have accepted new books while we waited.
    intake = _intake(args)
    if intake:
        return intake_status.Store(*intake)


def _eligible(store, root, book):
    key, uid = book[:2]
    signature = store.books.get(key)
    if not signature or signature['uuid'] != uid or signature['fmt'] != 'cbz':
        return False
    receipt = store.receipts[key]
    if receipt['kind'] != 'baseline' and receipt.get('archive') != 'ok':
        return False
    try:
        path, _ = batch.revision(root.resolve(), book)
        return signature['revision'] == list(file_revision(path, path.stat()))
    except (OSError, ValueError):
        return False


def _publish(store, done, books, failed, pending=()):
    updates = {}
    for book in books:
        key, uid = book[:2]
        signature = store.books.get(key)
        if not signature or signature['uuid'] != uid or signature['fmt'] != 'cbz':
            continue
        receipt = store.receipts[key]
        if receipt['kind'] != 'baseline' and receipt.get('archive') != 'ok':
            updates[key] = dict(tags='blocked')
            continue
        plan = done.get((key, uid))
        if plan is None:
            updates[key] = dict(tags='pending' if key in pending else 'failed' if key in failed else 'blocked')
            continue
        previous = receipt.get('processing', {})
        rev = signature['revision']
        same = rev and all(plan.get(k) == rev[i] for k, i in (
            ('inode', 1), ('mt', 2), ('size', 3), ('ctime', 4)))
        if isinstance(plan.get('tags'), list) and (same or previous.get('tags') == 'done'):
            updates[key] = dict(tags='done', proposals=len(plan['tags']))
        else:
            # Manual decisions survive a replacement under the same book identity.
            updates[key] = dict(tags='changed')
    return store.publish(updates)


def daily(args, *, journal=None, counts=None):
    batches = args.output / 'daily'
    done = _committed(args.baseline, batches)
    books = batch.books(args.library)
    queue = [book for book in books if book[:2] not in done]
    result = dict(new=len(queue), applied=False)
    if not args.apply:
        return result
    store = _store(args)
    if counts is None:
        counts = dict(inferred=0, repeated=0)
    if store:
        queue = [book for book in queue if _eligible(store, args.library.parent, book)]
        result['deferred'] = result['new'] - len(queue)
    counts.update(new=result['new'], deferred=result.get('deferred', 0))
    if not queue:
        if store:
            result['processing'] = _publish(store, done, books, set())
        return result
    args.ids = [book[0] for book in queue]
    pending = set()
    try:
        ready = _apply(args, batches, store, result, pending, journal, counts)
    except Exception:
        counts['failed'] = len(args.ids) - len(pending)
        if store:
            store.publish({key: dict(tags='pending' if key in pending else 'failed') for key in args.ids})
        raise
    if store:
        if ready:
            done = _committed(args.baseline, batches)
        result['processing'] = _publish(store, done, books, set(args.ids) - set(ready), pending)
    return result


def _apply(args, batches, store, result, pending, journal, counts):
    batches.mkdir(mode=0o700, exist_ok=True)
    (args.output / 'raw').mkdir(mode=0o700, exist_ok=True)

    def pause():
        reason = maintenance_events.pause_reason(args.app, store.library)
        if reason:
            return reason
        with closing(local_tags_stage._open(args.app.resolve())) as db:
            return intake_status.pressure(db)

    def on_infer(key):
        # Only eligible books reach inference. Count actual attempts, never checkpoint hits.
        counts['inferred'] += 1
        if store.receipts[key].get('processing', {}).get('tags') == 'done':
            counts['repeated'] += 1

    if journal:
        journal.begin('inference', dict(new=counts['new'], deferred=counts['deferred']),
                      'deferred' if counts['deferred'] else 'ok')
    stats = batch.run(args, pause=pause if store else None, on_infer=on_infer if journal and store else None)
    pending.update(stats.get('pending', ()))
    if pending:
        result.update(paused=stats['paused'], deferred=result['deferred'] + len(pending))
    counts.update(reused=stats.get('reused', 0), pages=stats.get('pages', 0),
                  failed=stats['failed'], deferred=result.get('deferred', 0))
    ready = stats['ready']
    if ready:
        if journal:
            journal.begin('commit', counts, 'partial' if stats['failed'] else 'deferred' if pending else 'ok')
        folder = batches / str(time.time_ns())
        local_tags_plan.write_plan(args.library, args.output, args.policy, folder, ready)
        plan = folder / 'plan.jsonl'
        if store:
            current = {book[0]: book for book in batch.books(args.library)}
            if any(key not in current or not _eligible(store, args.library.parent, current[key]) for key in ready):
                raise ValueError('Intake changed during inference')
        result.update(local_tags_stage.stage_batch(args.app, args.library, plan=plan, apply=folder/'backup'))
        counts.update(written=result.get('changes', 0), candidates=result.get('candidates', 0))
        plan.rename(folder/'committed.jsonl')
        counts['completed'] = len(ready)
    result['failed'] = stats['failed']
    return ready


def _journal(args):
    if not args.apply:
        return None
    try:
        intake = _intake(args)
        if intake and not intake[0].is_symlink() and intake[0].is_file() and intake[0].stat().st_nlink == 1:
            return maintenance_events.Journal(args.app.resolve(), intake[1], 'tags')
    except (OSError, sqlite3.Error, ValueError):
        # Only the locked worker's validation is authoritative.
        return None


def _run(args):
    journal = _journal(args)
    counts = dict(inferred=0, repeated=0, reused=0, written=0, completed=0, failed=0, deferred=0)
    if journal:
        journal.begin('wait_lock')
    try:
        with (args.output / 'run.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with intake_status.worker_lock(args.app if args.apply else None, wait=True):
                if journal:
                    journal.begin('intake')
                result = daily(args, journal=journal, counts=counts)
                if args.apply and result.get('changes'):
                    intake = _intake(args)
                    if intake:
                        intake_status.queue_gallery(args.app, intake[1])
    except BaseException as exc:
        if journal:
            state = 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed'
            if isinstance(exc, BlockingIOError) and journal.row['steps'][-1]['name'] == 'wait_lock':
                state = 'deferred'
            journal.finish(state, counts, type(exc).__name__)
        raise
    if journal:
        counts['updated'] = result.get('processing', {}).get('updated', 0)
        if counts['failed']:
            state, reason = ('partial' if counts['completed'] else 'failed'), 'book_error'
        elif counts['deferred']:
            state, reason = 'deferred', result.get('paused', 'intake')
        elif counts['repeated']:
            state, reason = 'partial', 'repeated'
        else:
            state, reason = ('ok' if counts['completed'] or counts['updated'] else 'unchanged'), ''
        journal.finish(state, counts, reason)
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
    result = _run(args)
    print(json.dumps(result))
    return int(bool(result.get('failed')))


if __name__ == '__main__':
    raise SystemExit(main())
