"""On-demand reporting over the daily worker's receipts. Never open an archive here."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3

from scripts.intake_status import worker_lock
from .database_maintenance import _connect


CHECKS = ('archive', 'pages_status', 'size_status', 'cover', 'thumbnails', 'index', 'vector')
STAGES = CHECKS + ('tags', 'creator', 'discovery')
SKIP = ('not_applicable', 'unsigned', 'baseline')
WAITING = ('pending', 'queued', 'blocked', 'disabled')
REVIEW = ('unknown', 'mismatch', 'changed', 'manual')


def describe(row):
    baseline = row['kind'] == 'baseline'
    checks = {k: row.get(k, 'baseline' if baseline else 'unavailable') for k in CHECKS}
    results = row.get('processing', {})
    for key in ('tags', 'creator', 'discovery'):
        checks[key] = results.get(key, 'baseline' if baseline else 'pending')
    if row.get('fmt') != 'cbz':
        checks['tags'] = checks['discovery'] = 'not_applicable'
    errors = {k for k, v in checks.items() if v not in SKIP + WAITING + REVIEW + ('ok', 'done')}
    hint = None
    if row.get('history_end'):
        state = row['history_end']
    elif errors:
        state = 'error'
        hint = next(k for k in checks if k in errors)
    elif any(v in REVIEW for v in checks.values()):
        state = 'review'
        hint = next(k for k, v in checks.items() if v in REVIEW)
    elif any(v in WAITING for v in checks.values()):
        state = 'waiting'
        hint = next(k for k, v in checks.items() if v in WAITING)
    else:
        state = 'baseline' if baseline else 'done'
    # Tag inference and discovery have independent retry queues. Never force a CBZ
    # check just because a downstream job failed.
    can_retry = (state == 'error' and not baseline and not row.get('retry')
                 and not row.get('retry_requested') and not errors.isdisjoint(CHECKS))
    return dict(row, checks=checks, state=state, can_retry=can_retry, hint=hint)


def _sidecar(app):
    path = app.with_name('.' + app.name + '.intake.db')
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError('Invalid intake database')
    return path


def _stamp(value):
    return datetime.fromisoformat(value).astimezone().strftime('%Y/%m/%d %H:%M:%S')


def report(app, directory, library, selected=None):
    app = Path(app).resolve(strict=True)
    path = _sidecar(app)
    if not path.exists():
        return dict(batches=[])
    with closing(_connect(Path(directory).resolve(strict=True) / 'metadata.db')) as meta:
        meta.execute('BEGIN')
        if not library or meta.execute('SELECT uuid FROM library_id').fetchall() != [(library,)]:
            raise ValueError('Library changed')
        books = {key: (uid, title, date) for key, uid, title, date in meta.execute(
            "SELECT id,uuid,title,date(timestamp,'localtime') FROM books")}
        if not books:
            raise ValueError('Empty catalog')
    with closing(_connect(path)) as db:
        db.execute('BEGIN')
        batches, tracked = [], set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='intake_history'").fetchone():
            batches = [(key, _stamp(key), count, False) for key, count in db.execute(
                "SELECT batch,count(*) FROM intake_history WHERE library=? GROUP BY batch ORDER BY batch DESC",
                (library,))]
            tracked = {book for book, in db.execute(
                "SELECT book FROM intake_history WHERE library=? AND receipt IS NULL", (library,))}
        # Group books without a retained event by their Calibre addition date.
        # Legacy metadata-only updates have no batch to migrate.
        days = defaultdict(list)
        for key, uid in db.execute("SELECT book,json_extract(signature,'$.uuid') FROM intake WHERE library=?",
                                   (library,)):
            if key not in tracked and key in books and books[key][0] == uid:
                days['base-' + (books[key][2] or '')].append(key)
        batches.extend((day, day[5:] or '—', len(days[day]), True) for day in sorted(days, reverse=True))
        if not batches:
            return dict(batches=[])
        selected = selected or batches[0][0]
        if selected not in {item[0] for item in batches}:
            raise ValueError('Batch expired')
        baseline = selected in days
        if baseline:
            records = db.execute("""
                SELECT book,'baseline',receipt,json_extract(signature,'$.fmt') FROM intake
                WHERE library=? AND book IN (SELECT value FROM json_each(?)) ORDER BY book DESC""",
                                 (library, json.dumps(days[selected])))
        else:
            records = db.execute("""
                SELECT h.book,h.kind,coalesce(h.receipt,i.receipt),NULL
                FROM intake_history h LEFT JOIN intake i USING(library,book)
                WHERE h.library=? AND h.batch=? ORDER BY h.book DESC""", (library, selected))
        rows = []
        eligible = {}
        for key, kind, raw, fmt in records:
            row = json.loads(raw)
            uid, title, _ = books.get(key, (None, None, None))
            if baseline:
                row.update(fmt=fmt)
            elif not row.get('history_end') and (not uid or uid != row.get('uuid')):
                row['history_end'] = 'removed'
            item = describe(row)
            item.update(book=key, event=kind, title=None if row.get('history_end') else title,
                        checked=_stamp(row['checked_at']) if row.get('checked_at') else None)
            rows.append(item)
            if item['can_retry']:
                eligible[key] = raw
    active = [row for row in rows if not row.get('history_end')]
    meters = {}
    for stage in STAGES:
        values = [r['checks'][stage] for r in active]
        meters[stage] = (sum(v in ('ok', 'done') for v in values), sum(v not in SKIP for v in values))
    token = hashlib.sha256(json.dumps([library, selected, eligible]).encode()).hexdigest() if eligible else ''
    return dict(batches=batches, selected=selected, baseline=baseline, rows=rows, meters=meters,
                counts=Counter(r['state'] for r in rows), retry=token, eligible=eligible)


def retry(app, directory, library, batch, book, token):
    app = Path(app).resolve(strict=True)
    with worker_lock(app):
        current = report(app, directory, library, batch)
        if not batch or not token or token != current.get('retry'):
            raise ValueError('Stale request')
        eligible = current['eligible']
        if book is not None and book not in eligible:
            raise ValueError('Not eligible')
        keys = [book] if book is not None else list(eligible)
        with closing(_connect(_sidecar(app), write=True)) as db, db:
            for key in keys:
                raw = eligible[key]
                updated = dict(json.loads(raw), retry=True, retry_requested=True)
                if db.execute("UPDATE intake SET receipt=? WHERE library=? AND book=? AND receipt=?",
                              (json.dumps(updated, sort_keys=True), library, key, raw)).rowcount != 1:
                    raise ValueError('Receipt changed')
        return len(keys)


def endpoint(app, config):
    from flask import abort, flash, g, make_response, redirect, request, url_for
    from flask_babel import gettext as _
    from .render_template import render_title_template

    args = app, config.config_calibre_dir, config.config_calibre_uuid
    enabled = config.schedule_auto_maintenance and not config.schedule_daily_paused
    data = None
    try:
        if config.config_use_google_drive or not all(args):
            raise ValueError('No local library')
        if request.method == 'POST':
            key = request.form.get('book')
            if key != 'all' and (not key or not key.isascii() or not key.isdigit() or len(key) > 18):
                abort(400)
            if not enabled:
                abort(409)
            batch = request.form.get('batch')
            count = retry(*args, batch, None if key == 'all' else int(key), request.form.get('token'))
            tw = getattr(getattr(g, 'user', None), 'locale', '') in ('zh_Hant_TW', 'zh_TW', 'zh-Hant-TW')
            flash(f'已排入下次維護，共 {count} 本。' if tw else _('Queued for next run: %(count)s', count=count),
                  'success')
            return redirect(url_for('admin.intake_dashboard', batch=batch), code=303)
        data = report(*args, request.args.get('batch'))
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError):
        if request.method == 'POST':
            abort(409)
    state = request.args.get('state', '')
    dense = request.args.get('dense') == '1'
    if data and data['batches']:
        rows = [r for r in data['rows'] if not state or r['state'] == state]
        size = 50 if dense else 25
        pages = max(1, (len(rows) + size - 1) // size)
        page = max(1, min(pages, request.args.get('p', 1, type=int)))
        data.update(total=len(data['rows']), rows=rows[(page - 1) * size:page * size], pages=pages, page=page)
    response = make_response(render_title_template(
        'admin_intake.html', page='admin', title=_('New books'), server_time=datetime.now(),
        intake=data, enabled=enabled, dense=dense, state=state))
    response.headers['Cache-Control'] = 'private, no-store'
    return response
