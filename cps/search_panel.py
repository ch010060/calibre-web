"""Search refinements share authorization and criteria with advanced search and smart shelves."""
from flask import g, request, url_for
from sqlalchemy import func

from . import calibre_db, creator_directory, creator_identity, db, search_aliases, search_exact, smart_filters
from .library_query import LIST_FILTERS


def parameters(args):
    keys = LIST_FILTERS + ("favorite", "later", "min_pages", "max_pages", "serie", "author_name", "publisher",
                           "ai_tags")
    values = {key: args[key].strip() for key in keys if args.get(key, "").strip()}
    if values.get("ai_tags") == "1":
        values.pop("ai_tags")
    tags = list(dict.fromkeys(filter(None, args.getlist("tag"))))
    if tags:
        values["tag"] = tags
    return values


def selection():
    if "search_selection" in g:
        return g.search_selection
    values = parameters(request.args)
    raw = {key: values[key] for key in LIST_FILTERS + ("min_pages", "max_pages") if key in values}
    extra = {key: values[key] for key in ("author_name", "publisher") if key in values}
    if "tag" in values:
        extra.update(include_tag=values["tag"], ai_tags=values.get("ai_tags", "1"))
    if "serie" in values:
        extra["include_serie"] = [values["serie"]]
    if extra:
        raw["advanced"] = extra
    for key in ("favorite", "later"):
        if key in values:
            raw[key] = True
    if (len(values.get("tag", ())) > 24 or values.get("ai_tags", "0") != "0"
            or any(values.get(key, "1") != "1" for key in ("favorite", "later"))):
        raise ValueError("篩選條件無效，最多可選擇 24 個標籤")
    rules, selected, labels = smart_filters._resolve(raw, include_archived=True) if raw else ({}, {}, {})
    allowed = None
    if rules:
        # Intersect after ranking so a filter cannot change the relative order of survivors.
        query = smart_filters._query(rules, labels, include_archived=True).with_entities(db.Books.id)
        allowed = {key for key, in query}
    g.search_selection = values, rules, selected, allowed
    return g.search_selection


def refine(ids):
    allowed = selection()[3]
    return ids if allowed is None else [key for key in ids if key in allowed]


def facets(ids):
    def counts(model, link, column):
        count = func.count(func.distinct(link.c.book))
        rows = (calibre_db.session.query(model.id, model.name, count).join(link, model.id == column)
                .filter(link.c.book.in_(ids)).group_by(model.id, model.name).order_by(count.desc(), model.name))
        return [dict(id=str(key), name=name, count=n) for key, name, n in rows]

    tags = smart_filters.tag_links(request.args.get("ai_tags") != "0")
    series = db.books_series_link
    return dict(tags=counts(db.Tags, tags, tags.c.tag), series=counts(db.Series, series, series.c.series))


def _hero(term):
    data = creator_identity.catalog()
    if not data:
        return None
    value = search_aliases.normalize(term)
    kind, name = value.split(":", 1) if value.startswith(("作者:", "社團:")) else (None, term)
    folded = creator_directory.fold(name)
    hits = [(k, row) for k, row in data["profiles"].items()
            if folded in row["terms"] and (not kind or kind == row["kind"])]
    if len(hits) != 1:
        return None
    key, row = hits[0]
    titles = creator_directory.visible(data, row["books"])
    if not titles:
        return None
    banner = None
    if creator_directory.smart_banner(data, key, row, titles):
        banner = url_for("web.creator_banner", key=key, variant="desktop")
    elif row.get("banner") and not row.get("badge"):
        banner = url_for("web.creator_banner", key=key)
    return dict(name=row["name"], kind=row["kind"], href=url_for("web.creator_directory", who=key),
                avatar=url_for("web.creator_portrait", key=key) if row["image"] else None,
                banner=banner, count=len(titles))


def context(term, rank, ids, error):
    values, rules, selected, _ = selection() if not error else ({}, {}, {}, None)
    url = None
    options = dict(tags=selected.get("include_tag", []), series=selected.get("include_serie", []))
    if rank:
        url = url_for("search.search_facets", query=term, rank=rank, ai=request.args.get("ai"), **values)
    elif ids:
        options = facets(ids)
    source = dict(kind="search", term=term, ai_tags="ai_tags" not in values)
    supported = search_exact.title_phrase(term) or not any(c in term for c in '"「」“”『』《》')
    return dict(values=values, rules=dict(rules, source=source) if supported and 0 < len(term) <= 256 else None,
                hero=_hero(term) if not error else None, error=error, page_counts=smart_filters.has_page_counts(),
                facets_url=url, **options)
