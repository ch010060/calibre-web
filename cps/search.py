#  This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
#    Copyright (C) 2022 OzzieIsaacs
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program. If not, see <http://www.gnu.org/licenses/>.

import json
import re
import secrets
from datetime import datetime, timedelta

from flask import Blueprint, g, request, redirect, url_for, abort, jsonify, flash
from flask import session as flask_session
from flask_login import current_user
from flask_babel import format_date
from flask_babel import gettext as _
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.expression import func, and_, or_, text
from sqlalchemy.sql.functions import coalesce

from . import logger, db, calibre_db, config, ub
from . import advanced_preferences, creator_identity, search_aliases, search_history, smart_filters
from .search_language import search_tags
from .cover_cache import cover_version
from . import search_breaker, search_cache, search_exact, search_meilisearch as meili, search_panel
from .usermanagement import login_required_if_no_ano
from .render_template import render_title_template
from .pagination import Pagination
from .library_query import apply_filters, has_list_filters, load_search_relations, search_page_query

search = Blueprint('search', __name__)

log = logger.create()


@search.route("/search", methods=["GET", "POST"])
@login_required_if_no_ano
def simple_search():
    values = request.form if request.method == 'POST' else request.args
    term = (values.get('query') or '').strip()
    # Legacy GET bookmarks without a mode must keep their keyword results.
    ai = values.get('ai') == '1'
    if request.method == 'POST' and 'ai' not in values:
        ai = getattr(config, 'ai_search_enabled', False) and meili.is_enabled()
    if term:
        filters = search_panel.parameters(values)
        if request.method == 'POST' and not filters:
            search_history.submit(term, 'ai' if ai else 'keyword')
        return redirect(url_for('web.books_list', data="search", sort_param='stored',
                                query=term, ai=1 if ai else None, **filters), 303 if request.method == 'POST' else 302)
    else:
        return render_title_template('search.html',
                                     searchterm="",
                                     result_count=0,
                                     title=_(u"Search"),
                                     page="search")


def _private_json(**values):
    response = jsonify(values)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@search.route('/ajax/search-history', methods=['GET', 'POST', 'DELETE'])
@search.route('/ajax/search-history/<int:item_id>', methods=['DELETE'])
def recent_searches(item_id=None):
    if not current_user.is_authenticated or current_user.is_anonymous:
        abort(403)
    return _private_json(**search_history.manage(item_id))


def _suggestion(book):
    return dict(id=book.id, title=book.title, authors=[a.name for a in book.authors if a.name != 'Unknown'],
                href=url_for('web.show_book', book_id=book.id),
                cover=url_for('web.get_cover', book_id=book.id, resolution='sm',
                              c=cover_version(config, book.path, book.last_modified)))


@search.route('/ajax/search-history/<int:item_id>/preview')
def history_preview(item_id):
    if not current_user.is_authenticated or current_user.is_anonymous:
        abort(403)
    refs = search_history.preview_refs(item_id)
    if not refs:
        return _private_json(books=[])
    books = (calibre_db.session.query(db.Books).options(selectinload(db.Books.authors))
             .filter(calibre_db.common_filters(True), db.Books.id.in_([key for key, _ in refs])))
    visible = {(book.id, book.uuid): book for book in books}
    return _private_json(books=[_suggestion(visible[tuple(ref)]) for ref in refs if tuple(ref) in visible])


def _stale_gallery_account():
    # A gallery may still be open after a different household member signs in.
    account = request.args.get("account")
    return account is not None and (current_user.is_anonymous or account != str(current_user.id))


@search.route("/advsearch", methods=['POST'])
@login_required_if_no_ano
def advanced_search():
    if _stale_gallery_account():
        abort(403)
    replay = "history_id" in request.form
    if replay:
        values = search_history.advanced_criteria(request.form["history_id"])
    else:
        values = request.form.to_dict()
        for key in smart_filters.MULTI:
            if key in values:
                values[key] = request.form.getlist(key)
    try:
        values = smart_filters.normalize({"advanced": values}).get("advanced", {})
    except ValueError:
        if replay:
            return _stale_advanced_search()
        abort(400)
    token = ""
    if current_user.is_authenticated and not current_user.is_anonymous:
        token = secrets.token_urlsafe(18)
        model = ub.SearchSnapshot
        uid = int(current_user.id)
        ub.session.add(model(user_id=uid, token=token, values_json=json.dumps(values)))
        ub.session.flush()
        # A tab keeps its own filters through pagination, sorting and saving.
        owned = ub.session.query(model.id).filter(model.user_id == uid)
        keep = owned.order_by(model.id.desc()).limit(12)
        ub.session.query(model).filter(model.user_id == uid, or_(
            model.created_at < datetime.utcnow() - timedelta(days=1),
            model.id.notin_(keep))).delete(synchronize_session=False)
        ub.session.commit()
        if values:
            search_history.submit(token, "advanced")
    else:
        flask_session['query'] = json.dumps(values)
    return redirect(url_for('web.books_list', data="advsearch", sort_param='stored', query=token))


def search_snapshot():
    token = request.args.get("query")
    if not token:
        if current_user.is_authenticated and not current_user.is_anonymous:
            abort(404)
        return json.loads(flask_session.get("query", "{}"))
    model = ub.SearchSnapshot
    row = ub.session.query(model).filter(
        model.user_id == int(current_user.id), model.token == token,
        model.created_at >= datetime.utcnow() - timedelta(days=1)).first()
    if row is None:
        abort(404)
    return json.loads(row.values_json)


@search.route("/advsearch", methods=['GET'])
@login_required_if_no_ano
def advanced_search_form():
    # Build custom columns names
    cc = calibre_db.get_cc_columns(config, filter_config_custom_read=True)
    return render_prepare_search_form(cc)


@search.route("/ajax/advanced-search", methods=["POST"])
@login_required_if_no_ano
def advanced_options():
    if _stale_gallery_account():
        return _private_json(error="登入帳號已變更，請重新整理頁面。"), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _private_json(error="請確認搜尋資料格式"), 400
    if data.get("action") != "counts" and (current_user.is_anonymous or not current_user.is_authenticated):
        return _private_json(error="請先登入"), 403
    try:
        return _private_json(**advanced_preferences.dispatch(data))
    except advanced_preferences.StaleSettings:
        return _private_json(error="其他裝置已更新設定，請重新整理頁面後再試。"), 409
    except (ValueError, OverflowError):
        return _private_json(error="條件已失效或資料格式有誤，請重新確認。"), 400


def adv_search_custom_columns(cc, term, q):
    for c in cc:
        if c.datatype == "datetime":
            custom_start = term.get('custom_column_' + str(c.id) + '_start')
            custom_end = term.get('custom_column_' + str(c.id) + '_end')
            if custom_start:
                q = q.filter(getattr(db.Books, 'custom_column_' + str(c.id)).any(
                    func.datetime(db.cc_classes[c.id].value) >= func.datetime(custom_start)))
            if custom_end:
                q = q.filter(getattr(db.Books, 'custom_column_' + str(c.id)).any(
                    func.datetime(db.cc_classes[c.id].value) <= func.datetime(custom_end)))
        else:
            custom_query = term.get('custom_column_' + str(c.id))
            if custom_query != '' and custom_query is not None:
                if c.datatype == 'bool':
                    q = q.filter(getattr(db.Books, 'custom_column_' + str(c.id)).any(
                        db.cc_classes[c.id].value == (custom_query == "True")))
                elif c.datatype == 'int' or c.datatype == 'float':
                    q = q.filter(getattr(db.Books, 'custom_column_' + str(c.id)).any(
                        db.cc_classes[c.id].value == custom_query))
                elif c.datatype == 'rating':
                    q = q.filter(getattr(db.Books, 'custom_column_' + str(c.id)).any(
                        db.cc_classes[c.id].value == int(float(custom_query) * 2)))
                else:
                    q = q.filter(getattr(db.Books, 'custom_column_' + str(c.id)).any(
                        func.lower(db.cc_classes[c.id].value).ilike("%" + custom_query + "%")))
    return q


def _filter_related(q, book, field, include, exclude):
    # One group per book keeps "match all" semantics without building an
    # unbounded chain of EXISTS expressions when a whole list is selected.
    linked = q.session.query(book).filter(book.isnot(None))
    if include:
        matched = linked.filter(field.in_(include))
        if len(include) > 1:
            matched = matched.group_by(book).having(func.count(func.distinct(field)) == len(include))
        q = q.filter(db.Books.id.in_(matched))
    if exclude:
        q = q.filter(~db.Books.id.in_(linked.filter(field.in_(exclude))))
    return q


def adv_search_language(q, include_languages_inputs, exclude_languages_inputs):
    link = db.books_languages_link.c
    return _filter_related(q, link.book, link.lang_code, include_languages_inputs, exclude_languages_inputs)


def adv_search_ratings(q, rating_high, rating_low):
    if rating_high:
        rating_high = int(float(rating_high) * 2)
        q = q.filter(db.Books.ratings.any(db.Ratings.rating <= rating_high))
    if rating_low:
        rating_low = int(float(rating_low) * 2)
        q = q.filter(db.Books.ratings.any(db.Ratings.rating >= rating_low))
    return q


def adv_search_read_status(read_status):
    if not config.config_read_column:
        if read_status == "True":
            db_filter = and_(ub.ReadBook.user_id == int(current_user.id),
                             ub.ReadBook.read_status == ub.ReadBook.STATUS_FINISHED)
        else:
            db_filter = coalesce(ub.ReadBook.read_status, 0) != ub.ReadBook.STATUS_FINISHED
    else:
        try:
            if read_status == "True":
                db_filter = db.cc_classes[config.config_read_column].value == True
            else:
                db_filter = coalesce(db.cc_classes[config.config_read_column].value, False) != True
        except (KeyError, AttributeError, IndexError):
            raise ValueError("已讀欄位已失效")
    return db_filter


def adv_search_extension(q, include_extension_inputs, exclude_extension_inputs):
    return _filter_related(q, db.Data.book, db.Data.format, include_extension_inputs, exclude_extension_inputs)


def adv_search_tag(q, include_tag_inputs, exclude_tag_inputs, include_ai=False):
    link = smart_filters.tag_links(include_ai).c
    return _filter_related(q, link.book, link.tag, include_tag_inputs, exclude_tag_inputs)


def adv_search_serie(q, include_series_inputs, exclude_series_inputs):
    link = db.books_series_link.c
    return _filter_related(q, link.book, link.series, include_series_inputs, exclude_series_inputs)


def adv_search_shelf(q, include_shelf_inputs, exclude_shelf_inputs):
    links = (q.session.query(ub.BookShelf.book_id).join(ub.Shelf)
             .filter(ub.BookShelf.book_id.isnot(None),
                     or_(ub.Shelf.user_id == int(current_user.id), ub.Shelf.is_public == 1)))
    if include_shelf_inputs:
        q = q.filter(db.Books.id.in_(links.filter(ub.BookShelf.shelf.in_(include_shelf_inputs))))
    if exclude_shelf_inputs:
        q = q.filter(~db.Books.id.in_(links.filter(ub.BookShelf.shelf.in_(exclude_shelf_inputs))))
    return q


def extend_search_term(term, selected, labels):
    """Use the validated labels instead of querying names again by unscoped ID."""
    parts = [term.get("author_name", "").replace("|", ","), term.get("book_title"), term.get("publisher"),
             term.get("comment")]
    for key, prefix in (("publishstart", _("Published after ")), ("publishend", _("Published before "))):
        if key in term:
            parts.append(prefix + format_date(datetime.strptime(term[key], "%Y-%m-%d"), format="medium"))
    for key, options in selected.items():
        prefix = "− " if key.startswith("exclude_") else ""
        parts.extend(prefix + entry["name"] for entry in options)
    if term.get("ai_tags") == "1":
        parts.append("納入 AI 辨識標籤" if str(getattr(current_user, "locale", "")).startswith("zh")
                     else "Include AI tags")
    if "ratinglow" in term:
        parts.append(_("Rating <= %(rating)s", rating=term["ratinglow"]))
    if "ratinghigh" in term:
        parts.append(_("Rating >= %(rating)s", rating=term["ratinghigh"]))
    if "read_status" in term:
        parts.append(_("Read Status = %(status)s", status=_("Yes") if term["read_status"] == "True" else _("No")))
    parts.extend(label + " " + term[key] for key, label in labels.items())
    return " + ".join(filter(None, parts))


def advanced_query(term, *, include_archived=False):
    """Build the same authorized book selection for live searches and smart shelves."""
    calibre_db.session.connection().connection.create_function("lower", 1, db.lcase)
    q = calibre_db.generate_linked_query(config.config_read_column, db.Books)
    q = q.filter(calibre_db.common_filters(True) if include_archived else calibre_db.common_filters())
    for field, kind, relation, name in (
            ("author_name", "作者", db.Books.authors, db.Authors.name),
            ("publisher", "社團", db.Books.publishers, db.Publishers.name)):
        value = term.get(field, "").strip()
        if not value:
            continue
        raw = value.replace(",", "|") if field == "author_name" else value
        if raw.startswith("="):
            q = q.filter(relation.any(name.collate("BINARY") == raw[1:].strip()))
            continue
        aliases = (creator_identity.book_ids(value, kind, include_archived=True) if include_archived
                   else creator_identity.book_ids(value, kind))
        if creator_identity.ambiguous(value, kind):
            match = relation.any(name == raw)
        else:
            # The custom lower() transliterates Japanese names. Keep the original script searchable.
            match = relation.any(or_(func.instr(name, raw) > 0, func.lower(name).ilike("%" + raw.lower() + "%")))
        if field == "author_name":
            match = smart_filters.author_condition(match, name == raw, aliases)
        elif aliases:
            match = or_(match, db.Books.id.in_(aliases))
        q = q.filter(match)
    if term.get("book_title"):
        q = q.filter(func.lower(db.Books.title).ilike("%" + term["book_title"].lower() + "%"))
    if term.get("publishstart"):
        q = q.filter(func.datetime(db.Books.pubdate) > func.datetime(term["publishstart"]))
    if term.get("publishend"):
        q = q.filter(func.datetime(db.Books.pubdate) < func.datetime(term["publishend"]))
    if term.get("read_status"):
        q = q.filter(adv_search_read_status(term["read_status"]))
    if term.get("comment"):
        q = q.filter(db.Books.comments.any(func.lower(db.Comments.text).ilike("%" + term["comment"] + "%")))
    if term.get("include_tag") or term.get("exclude_tag"):
        q = adv_search_tag(q, term.get("include_tag", []), term.get("exclude_tag", []), term.get("ai_tags") == "1")
    for key, predicate in (("serie", adv_search_serie), ("shelf", adv_search_shelf),
                           ("extension", adv_search_extension), ("language", adv_search_language)):
        if term.get("include_" + key) or term.get("exclude_" + key):
            q = predicate(q, term.get("include_" + key, []), term.get("exclude_" + key, []))
    q = adv_search_ratings(q, term.get("ratinglow"), term.get("ratinghigh"))
    if any(key.startswith("custom_column_") for key in term):
        cc = calibre_db.get_cc_columns(config, filter_config_custom_read=True)
        q = adv_search_custom_columns(cc, term, q)
    return q


def _stale_advanced_search():
    tw = getattr(current_user, "locale", "") in ("zh_Hant_TW", "zh_TW", "zh-Hant-TW")
    flash("部分搜尋條件已失效，請重新選取。" if tw else
          _("Some search criteria are no longer available. Please select them again."), "warning")
    return redirect(url_for("search.advanced_search_form"))


def render_adv_search_results(term, offset=None, order=None, limit=None):
    token = request.args.get("query", "")
    submitted = (token and not g.get("prefetch_page") and search_history.consume(token, "advanced", offset)
                 and not has_list_filters())
    sort = order[0] if order else [db.Books.sort]
    pagination = None
    try:
        term, selected, labels = smart_filters.advanced_values(term)
        q = advanced_query(term)
    except ValueError:
        # A saved tab can outlive the final book matching a selected facet.
        # Never broaden an old search by silently dropping unavailable criteria.
        if g.get("prefetch_page"):
            return "", 409
        return _stale_advanced_search()
    search_term = extend_search_term(term, selected, labels)

    q = apply_filters(q, config.config_read_column)
    if offset is not None and limit is not None:
        offset, limit = int(offset), int(limit)
        result_count = q.with_entities(db.Books.id).distinct().count()
        pagination = Pagination(offset // limit + 1, limit, result_count)
        rows = q.distinct().order_by(*sort, db.Books.id).offset(offset).limit(limit).all()
    else:
        rows = q.order_by(*sort, db.Books.id).all()
        result_count = len(rows)
    load_search_relations(calibre_db.session, rows)
    entries = calibre_db.order_authors(rows, list_return=True, combined=True)
    rendered = render_title_template('search.html', adv_searchterm=search_term,
                                     query=token, advanced_values=term, pagination=pagination,
                                     entries=entries, result_count=result_count,
                                     title=_(u"Advanced Search"), page="advsearch", order=order[1])
    if submitted and term:
        summary = search_term
        if getattr(current_user, "locale", "") in ("zh_Hant_TW", "zh_TW", "zh-Hant-TW"):
            summary = smart_filters.advanced_history_summary(term, selected, labels)
        search_history.record(term, "advanced", result_count, entries, summary)
    return rendered


def render_prepare_search_form(cc):
    tags = advanced_preferences.catalog()
    personal = advanced_preferences.initial(tags)
    series = calibre_db.session.query(db.Series)\
        .join(db.books_series_link)\
        .join(db.Books)\
        .filter(calibre_db.common_filters()) \
        .group_by(text('books_series_link.series'))\
        .order_by(db.Series.name)\
        .filter(calibre_db.common_filters()).all()
    shelves = ub.session.query(ub.Shelf)\
        .filter(or_(ub.Shelf.is_public == 1, ub.Shelf.user_id == int(current_user.id)))\
        .order_by(ub.Shelf.name).all()
    extensions = calibre_db.session.query(db.Data)\
        .join(db.Books)\
        .filter(calibre_db.common_filters()) \
        .group_by(db.Data.format)\
        .order_by(db.Data.format).all()
    if current_user.filter_language() == u"all":
        languages = calibre_db.speaking_language()
    else:
        languages = None
    return render_title_template('search_form.html', as_tags=tags, as_personal=personal,
                                 as_url=url_for('search.advanced_options'), languages=languages, extensions=extensions,
                                 series=series, shelves=shelves, title=_(u"Advanced Search"), cc=cc, page="advsearch")


_QUOTED_TEXT = re.compile(r'"[^"]+"|“[^”]+”|「[^」]+」|『[^』]+』|《[^》]+》')
_TITLE_QUERY = re.compile(r"^(?:書名|title)\s*:\s*(.+)$")
_QUERY_FILLERS = frozenset("a an and at by for from in of on or the to with looking find show me please".split())
_EXCLUSION = re.compile(
    r"不要|不含|不想|(?<!有)沒有|排除|避開|不喜歡|除了|以外|除く|なし|\b(?:not|without|exclude)\b")


def _query_tag_groups(query, vocabulary):
    """Match distinct query concepts against visible tags, including unspaced CJK."""
    # Positive coverage alone would reward exclusions. Preserve hybrid ranking.
    if len(query) > 256 or _EXCLUSION.search(query):
        return set(), []
    groups = set()
    compact = re.sub(r"\s*:\s*", ":", query)
    # Match literal qualified or composite labels before an alias inside
    # them can change their spelling. Leave standalone aliases to the ranker.
    literals = sorted((key for key in vocabulary if key and key in compact
                       and (":" in key or search_aliases.normalize_query(key) != key)),
                      key=len, reverse=True)
    if literals:
        boundary = r"[^\s,、。!?;]"
        literal_words = (re.escape(key).replace(":", r"\s*:\s*") for key in literals)
        pattern = r"(?<!" + boundary + ")(" + "|".join(literal_words) + ")(?!" + boundary + ")"
        parts = re.split(pattern, query)
        groups.update(frozenset([re.sub(r"\s*:\s*", ":", key)]) for key in parts[1::2])
        query = " ".join(parts[::2])
    # Fully qualified labels only participate in literal matches. In
    # particular, never reinterpret the suffix of an unknown namespace.
    if ":" in query:
        # A colon followed by a space can also introduce a list in prose.
        query = re.sub(r"(?<!\S)[^\s:]+:\s+", " ", query)
        query = re.sub(r"(?<!\S)[^\s:]+:\S+", " ", query)
    vocabulary = {key for key in vocabulary if ":" not in key}
    query = search_aliases.normalize_query(query)
    # Match complete CJK labels longest first. An isolated substring is
    # insufficient evidence, but two labels can occur in separate phrases.
    pieces = sorted((word for word in vocabulary if len(word) >= 2 and word in query
                     and any("\u3400" <= c <= "\u9fff" for c in word)), key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(word) for word in pieces)) if pieces else None
    remainder = []
    for token in dict.fromkeys(query.split()):
        token = token.strip(".,!?;、。")
        if not token or token in _QUERY_FILLERS:
            continue
        if token in vocabulary:
            groups.add(frozenset([token]))
            continue
        offset = 0
        if pattern:
            for match in pattern.finditer(token):
                groups.add(frozenset([match.group()]))
                remainder.append(token[offset:match.start()])
                offset = match.end()
        if offset:
            remainder.append(token[offset:])
            continue
        if len(token) >= 2:
            if token.isascii():
                word = re.compile(r"(?<![a-z0-9_])" + re.escape(token) + r"(?![a-z0-9_])")
                partial = frozenset(key for key in vocabulary if token in key and word.search(key))
            else:
                partial = frozenset(key for key in vocabulary if token in key)
            if partial:
                groups.add(partial)
                continue
        remainder.append(token)
    return groups, [part for part in remainder if part]


def _title_fragments(unquoted, groups, remainder):
    # A title fragment needs independent tag support. Ignore the text
    # already matched as tags, numeric-only fragments and punctuation.
    fragments = {part[i:i + 4] for part in remainder for i in range(len(part) - 3)
                 if any(c.isalpha() for c in part[i:i + 4])} if groups else set()
    # A raw four-character title fragment can straddle an alias. Keep it
    # only when at least two adjoining characters came from outside tags.
    if len(groups) > 1 and remainder:
        pairs = {part[i:i + 2] for part in remainder for i in range(len(part) - 1)
                 if part[i:i + 2].isalpha()}
        for token in unquoted.split():
            for i in range(len(token) - 3):
                if any(token[j:j + 2] in pairs for j in range(i, i + 3)):
                    fragments.add(token[i:i + 4])
    return fragments


def _ai_rerank_ids(term, ids):
    """Rank visible candidates by exact metadata and tag coverage, preserving hybrid ties."""
    query = search_aliases.normalize(term or "")
    if not query or not ids:
        return ids
    title_query = _TITLE_QUERY.match(query)
    if title_query:
        query = title_query.group(1)
    session = calibre_db.session
    title_rows = (session.query(db.Books.id, db.Books.title)
                  .filter(db.Books.id.in_(ids), calibre_db.common_filters(True)).all())
    titles = {bid: search_aliases.normalize(title or "") for bid, title in title_rows}
    if not titles:
        return []

    visible = list(titles)
    # Recall normally built this on the same connection. Restrict the vocabulary
    # as well as the matches: an invisible tag can affect longest-match parsing.
    catalog = _recall_catalog(cached_only=True)
    if catalog is not None:
        allowed = set(visible)
        labels = {tag: bids for tag, bids in catalog[1].items()
                  if (":" in query or ":" not in tag) and not bids.isdisjoint(allowed)}
    else:
        # A cold or stale catalog must never trigger a full scan just to rank a page.
        link = search_tags(session, visible)
        rows = session.query(link.name, func.group_concat(link.book)).group_by(link.name)
        labels = {}
        for tag, bids in rows:
            full = search_aliases.normalize(tag or "")
            if ":" in full:
                full = re.sub(r"\s*:\s*", ":", full)
            concept = search_aliases.ranking_label(full)
            if concept:
                labels.setdefault(concept, []).append(bids)
            if ":" in full and ":" in query:
                labels.setdefault(full, []).append(bids)
    # Keep titles and quoted phrases literal even when they contain an alias.
    quoted, unquoted = [], query
    if len(query) <= 256:
        quoted = [part[1:-1].strip() for part in _QUOTED_TEXT.findall(query) if part[1:-1].strip()]
        unquoted = _QUOTED_TEXT.sub(" ", query).strip()
    literal = quoted[0] if len(quoted) == 1 and not unquoted else query
    groups, remainder = _query_tag_groups("" if title_query else unquoted, set(labels))
    matches = dict.fromkeys(visible, 0)
    generic = set()
    for group in groups:
        if catalog is not None:
            books = {bid for tag in group for bid in labels[tag] if bid in allowed}
        else:
            books = {int(i) for tag in group for bids in labels[tag] for i in bids.split(",")}
        # "Manga" is often the medium in a request, not its subject.
        if len(groups) > 1 and group == {"漫畫"}:
            generic = books
            continue
        for bid in books:
            matches[bid] += 1

    # A single UNION ALL avoids loading ORM objects or issuing per-book queries.
    def values(link, column, model):
        return (session.query(func.group_concat(link.c.book), model.name)
                .join(model, column == model.id).filter(link.c.book.in_(visible)).group_by(model.id))

    names = values(db.books_authors_link, db.books_authors_link.c.author, db.Authors).union_all(
        values(db.books_publishers_link, db.books_publishers_link.c.publisher, db.Publishers),
        values(db.books_series_link, db.books_series_link.c.series, db.Series))
    exact = {int(bid) for bids, name in names
             if literal == search_aliases.normalize(name or "") for bid in bids.split(",")}
    tokens = query.split()

    fragments = _title_fragments(unquoted, groups, remainder)
    rank_tags = len(groups) > 1 or not remainder
    tags_only = len(groups) > 1 and not remainder and not quoted

    def score(bid):
        title = titles[bid]
        if query == title or literal == title:
            tier = 5
        elif bid in exact:
            tier = 4
        elif tags_only and matches[bid] + (bid in generic) == len(groups):
            # An incidental title substring should not outrank a complete
            # set of explicitly requested tags.
            tier = 3
        elif query in title or (quoted and all(part in title for part in quoted)):
            tier = 2
        else:
            tier = int(all(token in title for token in tokens))
        fragment = matches[bid] > 0 and any(word in title for word in fragments)
        return tier, fragment, matches[bid] if rank_tags or fragment else 0, bid in generic

    return sorted((bid for bid in dict.fromkeys(ids) if bid in titles), key=score, reverse=True)


def _apply_external_rerank(term, ids):
    """Reorder the top-N candidates using the configured cross-encoder reranker.

    If ai_rerank_enabled is False or ai_rerank_url is empty this is a no-op.
    Candidates beyond topN are appended after the reranked slice unchanged.
    """
    if not getattr(config, 'ai_rerank_enabled', False):
        return ids
    url = getattr(config, 'ai_rerank_url', '') or ''
    if not url:
        return ids
    topn = int(getattr(config, 'ai_rerank_topn', 20) or 20)
    topn = max(1, min(topn, len(ids)))
    candidates = ids[:topn]
    remainder = ids[topn:]

    # Fetch title + tags for passage construction; apply permission filter.
    title_rows = calibre_db.session.query(db.Books.id, db.Books.title)\
        .filter(db.Books.id.in_(candidates))\
        .filter(calibre_db.common_filters(True)).all()
    id_to_title = {int(bid): (title or '') for bid, title in title_rows}

    link = search_tags(calibre_db.session, list(id_to_title))
    tag_rows = calibre_db.session.query(link.book, link.name).all()
    id_to_tags = {}
    for bid, tname in tag_rows:
        id_to_tags.setdefault(int(bid), []).append(tname)

    ordered_candidates = []
    passages = []
    for i in candidates:
        title = id_to_title.get(i)
        if title is None:
            continue
        tags = id_to_tags.get(i, [])
        passages.append('{} {}'.format(title, ' '.join(tags)).strip())
        ordered_candidates.append(i)

    if not passages:
        return ids

    reranked_indices = meili.external_rerank(term, passages, topn=len(passages))
    if not reranked_indices:
        return ids

    reranked_ids = [ordered_candidates[i] for i in reranked_indices if i < len(ordered_candidates)]
    reranked_set = set(reranked_ids)
    for c in ordered_candidates:
        if c not in reranked_set:
            reranked_ids.append(c)
    return reranked_ids + remainder


def _visible_search_query():
    if has_list_filters() and "search_selection" not in g:
        query = calibre_db.generate_linked_query(config.config_read_column, db.Books.id)
        query = apply_filters(query, config.config_read_column).with_entities(db.Books.id)
    else:
        query = calibre_db.session.query(db.Books.id)
    return query.filter(calibre_db.common_filters(True))


def _visible_ranked_ids(ids):
    """Keep engine order, enforcing the same restrictions as the SQL list before paging."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        return []
    query = _visible_search_query()
    visible = set()
    for start in range(0, len(ids), 800):
        batch = ids[start:start + 800]
        visible.update(key for key, in query.filter(db.Books.id.in_(batch)))
    return [key for key in ids if key in visible]


def _recall_catalog(*, cached_only=False):
    """Cache only book metadata on the SQLite connection, never account visibility."""
    conn = calibre_db.session.connection()
    cached = conn.info.get("search_recall")
    if cached_only and (not cached or conn.connection.in_transaction):
        return None
    # data_version is connection-local and changes on external commits.
    # total_changes also detects writes through this connection.
    stamp = (conn.execute(text("PRAGMA calibre.data_version")).scalar(),
             conn.execute(text("SELECT total_changes()")).scalar())
    if not conn.connection.in_transaction and cached and cached[0] == stamp:
        return cached[1:]
    if cached_only:
        return None
    books = calibre_db.session.query(db.Books.id, db.Books.title).order_by(db.Books.id)
    titles = {bid: search_aliases.normalize(title or "") for bid, title in conn.execute(books.statement)}
    link = search_tags(calibre_db.session)
    query = calibre_db.session.query(link.name, func.group_concat(link.book)).group_by(link.name)
    labels = {}
    for name, bids in conn.execute(query.statement):
        full = re.sub(r"\s*:\s*", ":", search_aliases.normalize(name or ""))
        concept = search_aliases.ranking_label(full)
        books_with_tag = set(map(int, bids.split(",")))
        if concept:
            labels.setdefault(concept, set()).update(books_with_tag)
        if ":" in full:
            labels.setdefault(full, set()).update(books_with_tag)
    if not conn.connection.in_transaction:
        conn.info["search_recall"] = stamp, titles, labels
    return titles, labels


def _ai_candidate_window(term, ids):
    """Supplement the visible hybrid prefix without changing the shared engine cache."""
    top = ids[:300]
    query = search_aliases.normalize(term or "")
    if not query or len(query) > 256:
        return top
    title_query = _TITLE_QUERY.match(query)
    if title_query:
        query = title_query.group(1)
    quoted = [part[1:-1].strip() for part in _QUOTED_TEXT.findall(query) if part[1:-1].strip()]
    unquoted = _QUOTED_TEXT.sub(" ", query).strip()
    if title_query and not quoted:
        quoted, unquoted = [query], ""

    titles, labels = _recall_catalog()
    # Permissions and active list filters are evaluated afresh, including on cache hits.
    visible = {bid for bid, in calibre_db.session.connection().execute(_visible_search_query().statement)}
    literal = quoted[0] if len(quoted) == 1 and not unquoted else query
    exact, phrases = [], []
    match_phrases = any(len(p) >= 4 for p in quoted)
    for bid, title in titles.items():
        if bid not in visible:
            continue
        if title in (literal, query):
            exact.append(bid)
            if len(exact) == 20:
                break
        elif match_phrases and all(p in title for p in quoted):
            phrases.append(bid)
    if exact:
        return list(dict.fromkeys(top + exact))
    if not title_query and _EXCLUSION.search(unquoted):
        return top
    if title_query or not unquoted:
        return list(dict.fromkeys(top + phrases[:20]))

    vocabulary = {tag for tag, books in labels.items()
                  if (":" in unquoted or ":" not in tag) and not books.isdisjoint(visible)}
    groups, remainder = _query_tag_groups(unquoted, vocabulary)

    def covers_tags(bid):
        return all(any(bid in labels[tag] for tag in group) for group in groups)

    if quoted:
        # Disambiguate common series names before applying the supplement cap.
        matching = [bid for bid in phrases if covers_tags(bid)]
        return list(dict.fromkeys(top + (matching or phrases)[:20]))
    if len(groups) > 1 and not remainder:
        return ids[:500]
    if not (groups and remainder):
        return top

    words = {word for word in _title_fragments(unquoted, groups, remainder) if word.isalpha()}
    if not words:
        return top
    extra = []
    for bid, title in titles.items():
        if bid in visible and any(word in title for word in words) and covers_tags(bid):
            extra.append(bid)
            if len(extra) == 20:
                break
    return list(dict.fromkeys(top + extra))


def _keyword_ids(term, suggestion_limit=None, status=None):
    # Meilisearch's estimated total includes deleted and inaccessible documents.
    # Collect only IDs, keeping the common typeahead request small.
    offset = 0
    # Request slightly more than the default 1,000-hit window to avoid an
    # empty follow-up request at that boundary. Larger indexes still page.
    batch_size = 64 if suggestion_limit else 1024
    seen = set()
    visible = []
    while True:
        response = meili.search(term, offset, batch_size)
        if response is None:
            if status is not None:
                status['degraded'] = True
            return []  # SQL fallback rather than reporting a partial total.
        hits = response.get('hits') or []
        if not hits:
            break
        ids = [key for key in meili.extract_ids(response) if key not in seen]
        if not ids:
            break  # Guard against an engine ignoring the offset.
        seen.update(ids)
        visible.extend(_visible_ranked_ids(ids))
        if suggestion_limit and len(visible) >= suggestion_limit:
            return visible[:suggestion_limit]
        if len(hits) < batch_size:
            break
        offset += len(hits)
        batch_size = 1024
    # A short batch alone is not evidence of truncation. Only supplement the
    # default capped response, never ordinary pages or larger configured windows.
    if not suggestion_limit and len(seen) == 1000 and response.get("estimatedTotalHits") == 1000:
        visible.extend(search_exact.literal_tail(term, _visible_search_query(), seen))
    return visible


def _with_creator_matches(term, ids):
    # Preserve engine order and supplement only exact bylines or circle aliases.
    extra = creator_identity.book_ids(term, include_archived=True).difference(ids)
    return ids + _visible_ranked_ids(sorted(extra, reverse=True)) if extra else ids


def _rank_scope(term, exact=None):
    user = g.get("user")
    if not user or not user.is_authenticated or user.is_anonymous:
        return None
    library = (getattr(config, "config_calibre_uuid", None), getattr(config, "config_calibre_dir", None))
    if exact is None:
        exact = search_exact.resolve(term, _visible_search_query, request.args.get("ai_tags") != "0")
    return (user.id, library, term, exact, request.args.get("ai") == "1", config.config_books_per_page,
            search_panel.parameters(request.args), creator_identity.revision())


def ranked_ids(term):
    """Reject changed visibility instead of shifting books across an already displayed boundary."""
    try:
        search_panel.selection()
    except ValueError:
        return None
    scope = _rank_scope(term)
    ids = search_cache.ranking(scope, request.args.get("rank")) if scope else None
    return ids if ids and search_panel.refine(_visible_ranked_ids(ids)) == ids else None


@search.route("/ajax/search-facets")
@login_required_if_no_ano
def search_facets():
    ids = ranked_ids(request.args.get("query", "")) if request.args.get("rank") else None
    if not ids:
        return _private_json(expired=True), 409
    return _private_json(**search_panel.facets(ids))


def render_search_results(term, offset=None, order=None, limit=None):
    use_ai = request.args.get('ai') == '1'
    mode = 'ai' if use_ai else 'keyword'
    background = g.get("prefetch_page")
    token = request.args.get("rank")
    filters = search_panel.parameters(request.args)
    submitted = not (background or token or filters) and search_history.consume(term, mode, offset)
    ai_available = getattr(config, 'ai_search_enabled', False) and meili.is_enabled()
    ai_mode = use_ai and ai_available
    status = {'degraded': use_ai and not ai_mode}
    order_name = order[1] if order else 'new'

    def finish(entries, result_count, pagination, ids=None, error="", **options):
        if g.get("current_theme") == 1 and not background and not g.get("prefetch_covers"):
            options["search_panel"] = search_panel.context(term, options.get("rank"), ids, error)
        notice = None
        if status['degraded']:
            tw = getattr(current_user, 'locale', '') in ('zh_Hant_TW', 'zh_TW', 'zh-Hant-TW')
            if not options.get('relevance_order'):
                notice = ('搜尋服務暫時無法提供完整結果，已改用內建搜尋，搜尋歷史未更新。' if tw else
                          _('Showing built-in search results without updating search history.'))
            elif not ai_mode:
                notice = ('智慧搜尋暫時無法使用，已改用關鍵字搜尋，搜尋歷史未更新。' if tw else
                          _('Smart search unavailable. Showing keyword results without updating search history.'))
            else:
                notice = ('本次未取得完整的 AI 語意結果，已顯示可用結果，搜尋歷史未更新。' if tw else
                          _('Full AI results unavailable. Showing available results without updating search history.'))
            if status.get('keyword_only') or search_breaker.meili(config).snapshot()['state'] != 'closed':
                notice += ' 系統會自動重試。' if tw else ' ' + _('The system will retry automatically.')
            if submitted:
                flash(notice, 'warning')
        rendered = render_title_template('search.html', searchterm=term, query=term, adv_searchterm=term,
                                         ai_available=ai_available, active_ai=ai_mode, search_filtered=bool(filters),
                                         search_degraded=status['degraded'], search_notice=None if submitted else notice,
                                         pagination=pagination, entries=entries, result_count=result_count,
                                         title=_(u"Search"), page="search", **options)
        if submitted and not status['degraded']:
            search_history.record(term, mode, result_count, entries)
        return rendered

    def ranked_page(ids, rank, error="", *, relevance=True):
        off = max(0, int(offset or 0))
        lim = max(1, int(limit or config.config_books_per_page))
        pagination = Pagination(off // lim + 1, lim, len(ids))
        ordered_ids = ids[off:off + lim]
        query = calibre_db.generate_linked_query(config.config_read_column, db.Books)
        rows = search_page_query(query).filter(calibre_db.common_filters(True), db.Books.id.in_(ordered_ids)).all()
        by_id = {row[0].id: row for row in rows}
        ordered = [by_id[key] for key in ordered_ids if key in by_id]
        if not rank and not background and not filters:
            ub.store_combo_ids(ordered)
        entries = calibre_db.order_authors(ordered, list_return=True, combined=True)
        g.search_rank = rank
        return finish(entries, len(ids), pagination, ids, error, relevance_order=relevance, order=order_name, rank=rank)

    if token and not status["degraded"]:
        cached = ranked_ids(term)
        if cached:
            return ranked_page(cached, token)
    if background:
        # Never combine a newly computed ranking with a partially displayed one.
        return "", 409

    try:
        search_panel.selection()
    except ValueError as ex:
        return ranked_page([], None, str(ex))
    exact = search_exact.resolve(term, _visible_search_query, request.args.get("ai_tags") != "0")

    def show_ranked(ids):
        ids = search_panel.refine(ids)
        scope = _rank_scope(term, exact)
        rank = search_cache.save_ranking(scope, ids) if scope and not status["degraded"] else None
        return ranked_page(ids, rank)

    if exact.strict:
        return show_ranked(list(exact.ids))

    # Prefer Meilisearch if configured, fall back to SQL LIKE search
    if meili.is_enabled():
        try:
            if ai_mode:
                try:
                    candidates, _estimate = meili.ai_hybrid_search(term, status=status)
                    if status.get('keyword_only'):
                        ai_mode = False
                except Exception:
                    log.warning("Hybrid search unavailable, using keyword search")
                    status['degraded'] = True
                    ai_mode = False
            # An empty degraded response has already tried the keyword endpoint.
            if ai_mode and status['degraded'] and not candidates:
                ids = []
            elif ai_mode:
                ids = _visible_ranked_ids(candidates)
                try:
                    top = _ai_candidate_window(term, ids)
                except Exception:
                    log.warning("Could not supplement AI candidates, using hybrid order")
                    top = ids[:300]
                ids = list(dict.fromkeys(top + ids))
            else:
                ids = _keyword_ids(term, status=status)
            if ids or (exact.ids and not status["degraded"]):
                # When AI search is enabled, improve stability for tag-set matches
                # by re-ranking results so books matching *all* query tag tokens
                # appear before partial matches.
                if ai_mode:
                    # Rank a stable, visible window before paging. Leave the
                    # optional external model's existing workload unchanged.
                    window = len(top)
                    try:
                        top = _ai_rerank_ids(term, top)
                    except Exception:
                        pass
                    try:
                        top = _apply_external_rerank(term, top[:100]) + top[100:]
                    except Exception:
                        pass
                    ids = list(dict.fromkeys(top + ids[window:]))

                if not exact.creator:
                    ids = _with_creator_matches(term, ids)
                return show_ranked(exact.prioritize(ids) if exact.ids else ids)
        except Exception as ex:
            status['degraded'] = True
            log.error_or_exception(ex)

    # Fallback to original SQL search
    g.search_rank = None
    if status['degraded']:
        ai_mode = False
    join = db.books_series_link, db.Books.id == db.books_series_link.c.book, db.Series
    if exact.ids or filters:
        query = calibre_db.search_query(term, config, *join)
        rows = query.with_entities(db.Books.id)
        ordering = order[0] if order else [db.Books.sort]
        ids = exact.prioritize([key for key, in rows.order_by(*ordering)])
        if not exact.ids:
            # Refinements alone do not turn a sortable SQL result into a relevance snapshot.
            return ranked_page(search_panel.refine(ids), None, relevance=False)
        return show_ranked(ids)
    # Reuse the full SQL selection before paging, including when Meilisearch is offline.
    ids = [] if g.get("current_theme") == 1 else None
    entries, result_count, pagination = calibre_db.get_search_results(
        term, config, offset, order, limit, *join, result_ids=ids)
    return finish(entries, result_count, pagination, ids, order=order_name)


@search.route("/ajax/suggest", methods=["GET"])
@login_required_if_no_ano
def suggest():
    q = (request.args.get('q') or '').strip()
    if not q:
        return jsonify(suggestions=[])
    try:
        limit = int(request.args.get('limit') or 8)
    except ValueError:
        limit = 8
    limit = max(1, min(limit, 20))

    suggestions = []
    grouped = request.args.get('groups') == '1'
    unavailable = False

    try:
        query = calibre_db.session.query(db.Books).options(selectinload(db.Books.authors)) \
            .filter(calibre_db.common_filters(True))
        # Prefer Meilisearch if enabled
        if meili.is_enabled():
            ids = _keyword_ids(q, suggestion_limit=limit)
            if ids:
                if len(ids) < limit:
                    ids = _with_creator_matches(q, ids)[:limit]
                books = query.filter(db.Books.id.in_(ids)).all()
                by_id = {b.id: b for b in books}
                suggestions = [by_id[i] for i in ids if i in by_id]
        # Fallback to SQL (or when Meili returns no hits)
        if not suggestions:
            title = func.lower(db.Books.title).ilike(f"%{q.lower()}%")
            matches = creator_identity.book_ids(q, include_archived=True)
            if matches:
                query = query.filter(or_(title, db.Books.id.in_(matches))).order_by(title.desc())
            else:
                query = query.filter(title)
            suggestions = query.order_by(db.Books.timestamp.desc()).limit(limit).all()
        suggestions = [_suggestion(b) for b in suggestions]
    except Exception as ex:
        log.error_or_exception(ex)
        # Do not fail the UI; just return empty suggestions
        suggestions = []
        unavailable = True

    if not grouped:
        return _private_json(suggestions=suggestions)
    try:
        from .search_suggestions import categories
        groups = categories(q, calibre_db)
    except Exception as ex:
        # Keep book navigation and direct search available if a sidecar is missing.
        log.error_or_exception(ex)
        groups = {}
        unavailable = True
    return _private_json(suggestions=suggestions, groups=groups, unavailable=unavailable)
