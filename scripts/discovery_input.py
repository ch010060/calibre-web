"""Read comic discovery inputs offline. No Flask initialization or Calibre writes."""
from collections import defaultdict
from contextlib import closing, contextmanager
import json
from pathlib import Path
import runpy
import sqlite3

# Importing cps starts the web application. This pure module has no package imports.
_ranking = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'cps' / 'home_ranking.py'))
_normal = _ranking['_normal']
_generic = _ranking['is_generic_author']


@contextmanager
def _reader(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        yield db


def _directory(creators, edits):
    with _reader(creators) as db:
        if db.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('Unknown creator snapshot format')
        data = {k: json.loads(v) for k, v in db.execute(
            "SELECT key,value FROM directory WHERE key IN ('profiles','books')")}
    redirects = {}
    if edits and Path(edits).is_file():
        with _reader(edits) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='creator_merges'").fetchone():
                redirects = {alias: owner for alias, owner in db.execute('SELECT alias,canonical FROM creator_merges')
                             if all(data['profiles'].get(k, {}).get('kind') == '作者' for k in (alias, owner))}
    return data, redirects


def load_books(library, app, creators, edits):
    """Read one record per comic, newest first. Match credits and AI labels by UUID as well as id."""
    data, redirects = _directory(creators, edits)
    with _reader(library) as db:
        books = {i: dict(uuid=uid, title=title, path=path, manual=[], series=[], language='')
                 for i, uid, title, path in db.execute(
                     "SELECT id,uuid,title,path FROM books WHERE EXISTS "
                     "(SELECT 1 FROM data WHERE book=books.id AND format IN ('CBZ','CBR','CBT')) "
                     "ORDER BY timestamp DESC,id DESC")}
        tags = dict(db.execute('SELECT id,name FROM tags'))
        for i, tag in db.execute('SELECT book,tag FROM books_tags_link ORDER BY book,tag'):
            if i in books:
                books[i]['manual'].append(tags[tag])
        for i, name in db.execute('SELECT book,name FROM books_series_link l JOIN series s ON l.series=s.id '
                                  'ORDER BY book,s.id'):
            if i in books:
                books[i]['series'].append(name)
        for i, lang in db.execute('SELECT book,l.lang_code FROM books_languages_link b '
                                  'JOIN languages l ON b.lang_code=l.id ORDER BY book,b.item_order'):
            if i in books and not books[i]['language']:
                books[i]['language'] = lang

    labels = defaultdict(list)
    with _reader(app) as db:
        for i, uid, key, label in db.execute("SELECT book_id,book_uuid,tag_id,tag_name FROM ai_tag "
                                              "WHERE state IN ('accepted','promoted') ORDER BY book_id,tag_id"):
            if i in books and uid and uid == books[i]['uuid'] and label and label == tags.get(key):
                labels[i].append(label)

    for rank, (i, book) in enumerate(books.items()):
        # Mirror creator_identity.author_keys. Until discovery has matched the UUID,
        # a reused author id or a shared circle cannot establish a personal credit.
        saved = data['books'].get(str(i))
        authors = {}
        if saved and book['uuid'] and saved['uuid'] == book['uuid']:
            for key, label in saved['credits']:
                key = redirects.get(key, key)
                row = data['profiles'].get(key)
                if row and row['kind'] == '作者' and not _generic(label):
                    authors.setdefault(key, row['name'])
        seen = set(map(_normal, book['manual']))
        ai = []
        for label in labels[i]:
            key = _normal(label)
            if key and key not in seen:
                ai.append(label)
                seen.add(key)
        book.update(authors=tuple(authors), author='、'.join(authors.values()), ai=tuple(ai),
                    series=tuple(book['series']), manual=tuple(book['manual']), newest=len(books) - rank)
    return books


def user_scope(visible=None, *, app_session=None, library_session=None):
    """Return live visible UUIDs, hidden tag names and suppressed recommendation ids."""
    from flask_login import current_user

    if (not current_user or not current_user.is_authenticated or current_user.is_anonymous
            or not current_user.role_viewer()):
        return {}, set(), set()
    from cps import advanced_preferences, calibre_db, db, ub

    if visible is None:
        from cps import personal_home
        visible, _, _ = personal_home._visible()
    app_session = ub.session if app_session is None else app_session
    library_session = calibre_db.session if library_session is None else library_session
    allowed = {i: row['uuid'] for i, row in visible.items() if row['uuid']}
    blocked = {r.book_id for r in app_session.query(ub.HomeSignal).filter_by(user_id=current_user.id)
               if r.book_id in allowed and (r.dismissed or r.reduced or r.hidden)}
    # Book permissions cover manual links. AI annotations also need the account denylist.
    hidden = {_normal(t) for t in current_user.list_denied_tags() if t}
    _, state = advanced_preferences._read(app_session)
    if any(rule['enabled'] for rule in state['rules']):
        tags = [advanced_preferences._tag(i, name, 0) for i, name in
                library_session.query(db.Tags.id, db.Tags.name)]
        excluded = set(advanced_preferences._preview(tags, state)['hidden'])
        hidden.update(_normal(t['name']) for t in tags if t['id'] in excluded)
    return allowed, hidden, blocked


def for_reader(path, book_id, *, include_ai=True, limit=6, offset=0, access=None):
    """Use a library-local snapshot. Never accept an account or scope from the client."""
    from flask_login import current_user
    from .discovery_cache import page, scope_key

    allowed, hidden, blocked = user_scope() if access is None else access
    scope = scope_key(current_user.id, hidden_tags=hidden, include_ai=include_ai) if allowed else None
    return page(path, scope, book_id, allowed, limit, blocked=blocked, offset=offset)
