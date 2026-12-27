"""Resolve reviewed creator identities without changing Calibre's original bylines."""
import hashlib
from flask import current_app, has_request_context

from . import creator_directory as directory, home_ranking


def _authenticated():
    return has_request_context() and hasattr(current_app, 'login_manager') and bool(directory.current_user)


def catalog():
    return directory.catalog() if _authenticated() else None


def revision():
    """Invalidate ranked results and home metadata on a merge, undo or snapshot swap."""
    if not _authenticated() or not directory.allowed():
        return ''
    try:
        path = directory.location()
        edits = directory.sidecar('edits')
        state = []
        for file in (path, edits, edits.with_name(edits.name + '-wal')):
            try:
                stat = file.stat()
            except FileNotFoundError:
                if file == path:
                    return ''
                continue
            state.append((file.name, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns))
        return hashlib.sha256(repr(state).encode()).hexdigest()
    except OSError:
        return ''


def author_keys(book_id, uuid, data):
    """One credit may differ from the author ID on other books from the same circle."""
    row = data and data['books'].get(str(book_id))
    if not row or not uuid or row['uuid'] != uuid:
        return ()
    return tuple(dict.fromkeys(key for key, label in row['credits']
                               if not home_ranking.is_generic_author(label)
                               and data['profiles'].get(key, {}).get('kind') == '作者'))


def _matches(data, query, kind):
    return [row for row in data['profiles'].values()
            if (not kind or row['kind'] == kind) and query in row['terms']]


def ambiguous(term, kind):
    data = catalog()
    return bool(data and len(_matches(data, directory.fold(term), kind)) > 1)


def unique_book_ids(term):
    """Only a single exact profile (across both kinds) may take precedence."""
    data = catalog()
    rows = _matches(data, directory.fold(term), None) if data else []
    if len(rows) != 1:
        return frozenset()
    return frozenset(directory.visible(data, rows[0]['books'], include_archived=True))


def book_ids(term, kind=None, include_archived=False):
    """A broad search can list namesakes. A scoped filter must not merge them."""
    query = directory.fold(term or '')
    data = catalog() if query else None
    if not data:
        return frozenset()
    rows = _matches(data, query, kind)
    if kind and len(rows) > 1:
        rows = [row for row in rows if directory.fold(row['name']) == query]
        if len(rows) != 1:
            return frozenset()
    ids = {b for row in rows for b in row['books']}
    return frozenset(directory.visible(data, ids, include_archived=include_archived)) if ids else frozenset()


def author_book_ids(author_id):
    """Expand a visible Calibre author ID, never a name or a related creator."""
    data = catalog()
    if not data:
        return frozenset()
    key = data['original'].get(str(author_id))
    row = data['profiles'].get(key)
    if not row or row['kind'] != '作者':
        return frozenset()
    return frozenset(directory.visible(data, row['books']))
