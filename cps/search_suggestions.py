"""Account-scoped completions. Never cache visible names, counts or links."""
from flask import g, url_for
from sqlalchemy import func

from . import creator_directory, creator_identity, db, search_aliases, search_exact, smart_filters


def _creators(term, scope):
    data = creator_identity.catalog()
    if not data:
        return [], ()
    token = creator_directory.fold(term)
    matches = [(key, row) for key, row in data['profiles'].items()
               if (not scope or row['kind'] == scope) and any(token in name for name in row['terms'])]
    if not matches:
        return [], ()
    # Resolve aliases before applying the same UUID and visibility checks as the destination.
    titles = creator_directory.visible(data, {i for _, row in matches for i in row['books']})
    ranked = []
    for key, row in matches:
        count = len(titles.keys() & row['books'])
        if count:
            ranked.append((token not in row['terms'], -count, row['name'], key))
    result = []
    ranked.sort()
    for _, negative, name, key in ranked[:3]:
        row = data['profiles'][key]
        result.append(dict(name=name, count=-negative, kind=row['kind'],
                           href=url_for('web.creator_directory', who=key),
                           portrait=url_for('web.creator_portrait', key=key) if row.get('image') else None))
    # Related tags require an unambiguous, exact identity, including exact aliases.
    if ranked and not ranked[0][0] and (len(ranked) == 1 or ranked[1][0]):
        return result, titles.keys() & data['profiles'][ranked[0][-1]]['books']
    return result, ()


def _labels(library, token, vocabulary, kind, related=()):
    is_tag = kind == '標籤'
    target = search_aliases.canonical_label(token) if is_tag else token
    keys = {key for name, ids in vocabulary.items() if token in name or target == name for key in ids}
    if not keys and not related:
        return []
    if is_tag:
        links = smart_filters.tag_links(bool(g.get('user'))).c
        model, column = db.Tags, links.tag
    else:
        links = db.books_series_link.c
        model, column = db.Series, links.series
    # Restrict related tags to this creator's visible works. Do not run one query per book.
    where = column.in_(keys) if keys else links.book.in_(related)
    rows = (library.session.query(model.name, func.count(db.Books.id.distinct()))
            .select_from(db.Books).join(links.book.table, links.book == db.Books.id)
            .join(model, column == model.id).filter(library.common_filters(True), where)
            .group_by(model.name))
    ranked = []
    for name, count in rows:
        full = search_aliases.normalize(name)
        label = search_aliases.ranking_label(full) if is_tag else full
        ranked.append((token != full, target != label, -count, name))
    return [dict(name=name, count=-negative, query=kind + ':' + name)
            for _, _, negative, name in sorted(ranked)[:4]]


def categories(term, library):
    token = search_exact.label_key(term)
    if not token or len(token) > 256:
        return {}
    scope = ''
    if token.startswith(('作者:', '社團:', '標籤:', '系列:')):
        scope, token = token.split(':', 1)
        token = token.strip()
        if not token:
            return {}
    groups = {}
    related = ()
    if scope in ('', '作者', '社團'):
        groups['creators'], related = _creators(token, scope)
    if scope in ('', '標籤', '系列'):
        tags, series, _ = search_exact._vocabulary(library.session)
        if scope != '系列':
            groups['tags'] = _labels(library, token, tags, '標籤', related)
        if scope != '標籤':
            groups['series'] = _labels(library, token, series, '系列')
    return groups
