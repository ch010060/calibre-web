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
from datetime import datetime

from flask import Blueprint, request, redirect, url_for, flash, jsonify
from flask import session as flask_session
from flask_login import current_user
from flask_babel import format_date
from flask_babel import gettext as _
from sqlalchemy.sql.expression import func, not_, and_, or_, text, true
from sqlalchemy.sql.functions import coalesce

from . import logger, db, calibre_db, config, ub
from . import search_meilisearch as meili
from .usermanagement import login_required_if_no_ano
from .render_template import render_title_template
from .pagination import Pagination
from .library_query import apply_filters, has_list_filters, load_search_relations

search = Blueprint('search', __name__)

log = logger.create()


@search.route("/search", methods=["GET"])
@login_required_if_no_ano
def simple_search():
    term = request.args.get("query")
    ai = request.args.get("ai")
    if term:
        if ai:
            return redirect(url_for('web.books_list', data="search", sort_param='stored', query=term.strip(), ai=1))
        return redirect(url_for('web.books_list', data="search", sort_param='stored', query=term.strip()))
    else:
        return render_title_template('search.html',
                                     searchterm="",
                                     result_count=0,
                                     title=_(u"Search"),
                                     page="search")


@search.route("/advsearch", methods=['POST'])
@login_required_if_no_ano
def advanced_search():
    values = dict(request.form)
    params = ['include_tag', 'exclude_tag', 'include_serie', 'exclude_serie', 'include_shelf', 'exclude_shelf',
              'include_language', 'exclude_language', 'include_extension', 'exclude_extension']
    for param in params:
        values[param] = list(request.form.getlist(param))
    flask_session['query'] = json.dumps(values)
    return redirect(url_for('web.books_list', data="advsearch", sort_param='stored', query=""))


@search.route("/advsearch", methods=['GET'])
@login_required_if_no_ano
def advanced_search_form():
    # Build custom columns names
    cc = calibre_db.get_cc_columns(config, filter_config_custom_read=True)
    return render_prepare_search_form(cc)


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


def adv_search_language(q, include_languages_inputs, exclude_languages_inputs):
    if current_user.filter_language() != "all":
        q = q.filter(db.Books.languages.any(db.Languages.lang_code == current_user.filter_language()))
    else:
        for language in include_languages_inputs:
            q = q.filter(db.Books.languages.any(db.Languages.id == language))
        for language in exclude_languages_inputs:
            q = q.filter(not_(db.Books.languages.any(db.Languages.id == language)))
    return q


def adv_search_ratings(q, rating_high, rating_low):
    if rating_high:
        rating_high = int(rating_high) * 2
        q = q.filter(db.Books.ratings.any(db.Ratings.rating <= rating_high))
    if rating_low:
        rating_low = int(rating_low) * 2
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
            log.error("Custom Column No.{} does not exist in calibre database".format(config.config_read_column))
            flash(_("Custom Column No.%(column)d does not exist in calibre database",
                    column=config.config_read_column),
                  category="error")
            return true()
    return db_filter


def adv_search_extension(q, include_extension_inputs, exclude_extension_inputs):
    for extension in include_extension_inputs:
        q = q.filter(db.Books.data.any(db.Data.format == extension))
    for extension in exclude_extension_inputs:
        q = q.filter(not_(db.Books.data.any(db.Data.format == extension)))
    return q


def adv_search_tag(q, include_tag_inputs, exclude_tag_inputs):
    for tag in include_tag_inputs:
        q = q.filter(db.Books.tags.any(db.Tags.id == tag))
    for tag in exclude_tag_inputs:
        q = q.filter(not_(db.Books.tags.any(db.Tags.id == tag)))
    return q


def adv_search_serie(q, include_series_inputs, exclude_series_inputs):
    for serie in include_series_inputs:
        q = q.filter(db.Books.series.any(db.Series.id == serie))
    for serie in exclude_series_inputs:
        q = q.filter(not_(db.Books.series.any(db.Series.id == serie)))
    return q

def adv_search_shelf(q, include_shelf_inputs, exclude_shelf_inputs):
    q = q.outerjoin(ub.BookShelf, db.Books.id == ub.BookShelf.book_id)\
        .filter(or_(ub.BookShelf.shelf == None, ub.BookShelf.shelf.notin_(exclude_shelf_inputs)))
    if len(include_shelf_inputs) > 0:
        q = q.filter(ub.BookShelf.shelf.in_(include_shelf_inputs))
    return q

def extend_search_term(searchterm,
                       author_name,
                       book_title,
                       publisher,
                       pub_start,
                       pub_end,
                       tags,
                       rating_high,
                       rating_low,
                       read_status,
                       ):
    searchterm.extend((author_name.replace('|', ','), book_title, publisher))
    if pub_start:
        try:
            searchterm.extend([_(u"Published after ") +
                               format_date(datetime.strptime(pub_start, "%Y-%m-%d"),
                                           format='medium')])
        except ValueError:
            pub_start = u""
    if pub_end:
        try:
            searchterm.extend([_(u"Published before ") +
                               format_date(datetime.strptime(pub_end, "%Y-%m-%d"),
                                           format='medium')])
        except ValueError:
            pub_end = u""
    elements = {'tag': db.Tags, 'serie':db.Series, 'shelf':ub.Shelf}
    for key, db_element in elements.items():
        tag_names = calibre_db.session.query(db_element).filter(db_element.id.in_(tags['include_' + key])).all()
        searchterm.extend(tag.name for tag in tag_names)
        tag_names = calibre_db.session.query(db_element).filter(db_element.id.in_(tags['exclude_' + key])).all()
        searchterm.extend(tag.name for tag in tag_names)
    language_names = calibre_db.session.query(db.Languages). \
        filter(db.Languages.id.in_(tags['include_language'])).all()
    if language_names:
        language_names = calibre_db.speaking_language(language_names)
    searchterm.extend(language.name for language in language_names)
    language_names = calibre_db.session.query(db.Languages). \
        filter(db.Languages.id.in_(tags['exclude_language'])).all()
    if language_names:
        language_names = calibre_db.speaking_language(language_names)
    searchterm.extend(language.name for language in language_names)
    if rating_high:
        searchterm.extend([_(u"Rating <= %(rating)s", rating=rating_high)])
    if rating_low:
        searchterm.extend([_(u"Rating >= %(rating)s", rating=rating_low)])
    if read_status:
        searchterm.extend([_(u"Read Status = %(status)s", status=read_status)])
    searchterm.extend(ext for ext in tags['include_extension'])
    searchterm.extend(ext for ext in tags['exclude_extension'])
    # handle custom columns
    searchterm = " + ".join(filter(None, searchterm))
    return searchterm, pub_start, pub_end


def render_adv_search_results(term, offset=None, order=None, limit=None):
    sort = order[0] if order else [db.Books.sort]
    pagination = None

    cc = calibre_db.get_cc_columns(config, filter_config_custom_read=True)
    calibre_db.session.connection().connection.connection.create_function("lower", 1, db.lcase)
    query = calibre_db.generate_linked_query(config.config_read_column, db.Books)
    q = query.outerjoin(db.books_series_link, db.Books.id == db.books_series_link.c.book)\
        .outerjoin(db.Series)\
        .filter(calibre_db.common_filters(True))

    # parse multi selects to a complete dict
    tags = dict()
    elements = ['tag', 'serie', 'shelf', 'language', 'extension']
    for element in elements:
        tags['include_' + element] = term.get('include_' + element)
        tags['exclude_' + element] = term.get('exclude_' + element)

    author_name = term.get("author_name")
    book_title = term.get("book_title")
    publisher = term.get("publisher")
    pub_start = term.get("publishstart")
    pub_end = term.get("publishend")
    rating_low = term.get("ratinghigh")
    rating_high = term.get("ratinglow")
    description = term.get("comment")
    read_status = term.get("read_status")
    if author_name:
        author_name = author_name.strip().lower().replace(',', '|')
    if book_title:
        book_title = book_title.strip().lower()
    if publisher:
        publisher = publisher.strip().lower()

    search_term = []
    cc_present = False
    for c in cc:
        if c.datatype == "datetime":
            column_start = term.get('custom_column_' + str(c.id) + '_start')
            column_end = term.get('custom_column_' + str(c.id) + '_end')
            if column_start:
                search_term.extend([u"{} >= {}".format(c.name,
                                                       format_date(datetime.strptime(column_start, "%Y-%m-%d").date(),
                                                                   format='medium')
                                                       )])
                cc_present = True
            if column_end:
                search_term.extend([u"{} <= {}".format(c.name,
                                                       format_date(datetime.strptime(column_end, "%Y-%m-%d").date(),
                                                                   format='medium')
                                                       )])
                cc_present = True
        elif term.get('custom_column_' + str(c.id)):
            search_term.extend([(u"{}: {}".format(c.name, term.get('custom_column_' + str(c.id))))])
            cc_present = True

    if any(tags.values()) or author_name or book_title or publisher or pub_start or pub_end or rating_low \
       or rating_high or description or cc_present or read_status:
        search_term, pub_start, pub_end = extend_search_term(search_term,
                                                             author_name,
                                                             book_title,
                                                             publisher,
                                                             pub_start,
                                                             pub_end,
                                                             tags,
                                                             rating_high,
                                                             rating_low,
                                                             read_status)
        if author_name:
            q = q.filter(db.Books.authors.any(func.lower(db.Authors.name).ilike("%" + author_name + "%")))
        if book_title:
            q = q.filter(func.lower(db.Books.title).ilike("%" + book_title + "%"))
        if pub_start:
            q = q.filter(func.datetime(db.Books.pubdate) > func.datetime(pub_start))
        if pub_end:
            q = q.filter(func.datetime(db.Books.pubdate) < func.datetime(pub_end))
        q = q.filter(adv_search_read_status(read_status))
        if publisher:
            q = q.filter(db.Books.publishers.any(func.lower(db.Publishers.name).ilike("%" + publisher + "%")))
        q = adv_search_tag(q, tags['include_tag'], tags['exclude_tag'])
        q = adv_search_serie(q, tags['include_serie'], tags['exclude_serie'])
        q = adv_search_shelf(q, tags['include_shelf'], tags['exclude_shelf'])
        q = adv_search_extension(q, tags['include_extension'], tags['exclude_extension'])
        q = adv_search_language(q, tags['include_language'], tags['exclude_language'])
        q = adv_search_ratings(q, rating_high, rating_low)

        if description:
            q = q.filter(db.Books.comments.any(func.lower(db.Comments.text).ilike("%" + description + "%")))

        # search custom columns
        try:
            q = adv_search_custom_columns(cc, term, q)
        except AttributeError as ex:
            log.debug_or_exception(ex)
            flash(_("Error on search for custom columns, please restart Calibre-Web"), category="error")

    q = apply_filters(q, config.config_read_column).order_by(*sort).all()
    flask_session['query'] = json.dumps(term)
    if not has_list_filters():
        ub.store_combo_ids(q)
    result_count = len(q)
    if offset is not None and limit is not None:
        offset = int(offset)
        limit_all = offset + int(limit)
        pagination = Pagination((offset / (int(limit)) + 1), limit, result_count)
    else:
        offset = 0
        limit_all = result_count
    load_search_relations(calibre_db.session, q[offset:limit_all])
    entries = calibre_db.order_authors(q[offset:limit_all], list_return=True, combined=True)
    return render_title_template('search.html',
                                 adv_searchterm=search_term,
                                 pagination=pagination,
                                 entries=entries,
                                 result_count=result_count,
                                 title=_(u"Advanced Search"), page="advsearch",
                                 order=order[1])


def render_prepare_search_form(cc):
    # prepare data for search-form
    tags = calibre_db.session.query(db.Tags)\
        .join(db.books_tags_link)\
        .join(db.Books)\
        .filter(calibre_db.common_filters()) \
        .group_by(text('books_tags_link.tag'))\
        .order_by(db.Tags.name).all()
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
    return render_title_template('search_form.html', tags=tags, languages=languages, extensions=extensions,
                                 series=series,shelves=shelves, title=_(u"Advanced Search"), cc=cc, page="advsearch",preferred_tags=current_user.preferred_tags)


def _ai_rerank_ids(term, ids):
    """Rerank AI search results: title matches rank above tag-set matches.

    Scoring per book (higher = better):
      title_full   (query is substring of title):            30
      title_all    (all tokens appear in title):             20
      tag_full     (ALL query tokens match tags, N groups):  N * 4
      title_any    (any single token appears in title):       1
      tag_partial  (k < N groups matched):                   k

    Priority tiers (highest to lowest):
      1. Exact title substring match (30)
      2. All tokens in title (20)
      3. All query tag groups matched (N*4, always ≥ 4)
      4. Partial tag matches (1 per group)
      5. Any token in title (1) — single keyword in title is a weak tiebreaker only

    title_any=1 ensures any partial tag match (k≥2 groups → score≥2) beats a
    book that merely has one query keyword somewhere in its title.

    When all scores are zero the engine (Meilisearch) order is preserved unchanged,
    so a pure-name query that produces no tag hits is not silently re-sorted.
    """
    if not term or not ids:
        return ids
    q_normalized = meili._normalize_ai_query(term)
    tokens = [t for t in q_normalized.split() if t]
    token_set = set(tokens)
    if not token_set:
        return ids

    # Fetch titles for candidate books; apply common_filters so scores are only
    # computed over books this user is permitted to see (matches the subsequent
    # permission filter at render_search_results and prevents cross-user ranking drift).
    title_rows = calibre_db.session.query(db.Books.id, db.Books.title)\
        .filter(db.Books.id.in_(list(ids)))\
        .filter(calibre_db.common_filters(True)).all()
    book_titles = {int(bid): (title or '').lower() for bid, title in title_rows}

    # Fetch tag names for candidate books.
    tag_rows = calibre_db.session.query(
        db.books_tags_link.c.book,
        db.Tags.name
    ).join(db.Tags, db.books_tags_link.c.tag == db.Tags.id)\
        .filter(db.books_tags_link.c.book.in_(list(ids))).all()

    book_tags = {i: set() for i in ids}
    for bid, tname in tag_rows:
        try:
            book_tags[int(bid)].add(tname)
        except Exception:
            continue

    present_tags = {tname for _, tname in tag_rows if tname}

    # Build tag groups with CJK synonym handling and substring containment.
    # Substring check handles multi-char Chinese queries that whitespace-split
    # into a single token which is a prefix/suffix/substring of a tag name.
    seen_in_groups: set = set()
    groups = []
    if '中文' in token_set or '漢語' in token_set:
        if '中文' in present_tags or '漢語' in present_tags:
            # Exact standalone tags (rare in most libraries).
            groups.append({'中文', '漢語'})
            seen_in_groups.update({'中文', '漢語'})
        else:
            # Substring fallback: catches "語言:漢語", "翻譯者:xxx中文版" etc.
            sub = {tag for tag in present_tags if '漢語' in tag or '中文' in tag}
            if sub:
                groups.append(sub)
                seen_in_groups.update(sub)
    for t in token_set:
        if t in {'中文', '漢語'}:
            continue  # already handled above
        if t in present_tags:
            groups.append({t})
            seen_in_groups.add(t)
        else:
            # CJK substring containment: token inside tag or tag inside token.
            sub = {tag for tag in present_tags if tag not in seen_in_groups and (t in tag or tag in t)}
            if sub:
                groups.append(sub)
                seen_in_groups.update(sub)

    query_lower = q_normalized.lower()
    tokens_lower = [t.lower() for t in tokens]
    orig_pos = {i: pos for pos, i in enumerate(ids)}

    def score(i):
        title = book_titles.get(i, '')
        if query_lower and query_lower in title:
            title_score = 30
        elif tokens_lower and all(t in title for t in tokens_lower):
            title_score = 20
        elif any(t in title for t in tokens_lower):
            title_score = 1
        else:
            title_score = 0
        matched = sum(1 for g in groups if book_tags.get(i, set()).intersection(g))
        # Full tag match: N*4 so that N≥2 full-tag always beats title_any(5).
        # Partial: 1 per matched group.
        tag_score = matched * 4 if (groups and matched == len(groups)) else matched
        return title_score + tag_score

    scores = {i: score(i) for i in ids}

    # Preserve engine order when nothing matches — never make results worse.
    if not any(scores.values()):
        return ids

    ordered_ids = sorted(ids, key=lambda i: (-scores.get(i, 0), orig_pos.get(i, 0)))
    return list(dict.fromkeys(ordered_ids))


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

    tag_rows = calibre_db.session.query(db.books_tags_link.c.book, db.Tags.name)\
        .join(db.Tags, db.books_tags_link.c.tag == db.Tags.id)\
        .filter(db.books_tags_link.c.book.in_(candidates)).all()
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


def render_search_results(term, offset=None, order=None, limit=None):
    # Prefer Meilisearch if configured, fall back to SQL LIKE search
    if meili.is_enabled():
        try:
            use_ai = bool(request.args.get('ai')) or bool(request.args.get('ai') == '1')
            ai_mode = use_ai and getattr(config, 'ai_search_enabled', False)
            ids = []
            total = 0
            if ai_mode:
                ids, total = meili.ai_hybrid_search(term)
            else:
                ms = meili.search(term, offset or 0, limit or config.config_books_per_page)
                if ms and ms.get('hits'):
                    ids = meili.extract_ids(ms)
                    total = int(ms.get('estimatedTotalHits') or ms.get('nbHits') or len(ids))
            if ids:
                # When AI search is enabled, improve stability for tag-set matches
                # by re-ranking results so books matching *all* query tag tokens
                # appear before partial matches.
                ordered_ids = ids
                if ai_mode:
                    try:
                        ordered_ids = _ai_rerank_ids(term, ids)
                    except Exception:
                        ordered_ids = ids
                    try:
                        ordered_ids = _apply_external_rerank(term, ordered_ids)
                    except Exception:
                        pass

                # Fetch matching books preserving relevance order.
                #
                # For template compatibility we must return the same "combo" shape
                # used by other search flows:
                #   (Books, is_archived, read_status)
                # so that templates can use `entry.Books` and `entry[2]`.
                q = calibre_db.generate_linked_query(config.config_read_column, db.Books) \
                    .outerjoin(db.books_series_link, db.Books.id == db.books_series_link.c.book) \
                    .outerjoin(db.Series) \
                    .filter(calibre_db.common_filters(True)) \
                    .filter(db.Books.id.in_(ordered_ids)) \
                    .all()

                # Order results according to Meilisearch/AI list
                by_id = {t[0].id: t for t in q}
                ordered = [by_id[i] for i in ordered_ids if i in by_id]

                off = int(offset or 0)
                lim = int(limit or config.config_books_per_page)
                pagination = Pagination((off / lim + 1), lim, total)

                # Store combined ids for UI paging/history (expects element[0].id).
                if not has_list_filters():
                    ub.store_combo_ids(ordered)
                load_search_relations(calibre_db.session, ordered)
                entries = calibre_db.order_authors(ordered, list_return=True, combined=True)
                order_name = None
                try:
                    order_name = order[1]
                except Exception:
                    order_name = 'new'
                return render_title_template('search.html',
                                             searchterm=term,
                                             pagination=pagination,
                                             query=term,
                                             adv_searchterm=term,
                                             entries=entries,
                                             result_count=total,
                                             relevance_order=True,
                                             title=_(u"Search"),
                                             page="search",
                                             order=order_name)
        except Exception as ex:
            log.error_or_exception(ex)

    # Fallback to original SQL search
    join = db.books_series_link, db.Books.id == db.books_series_link.c.book, db.Series
    entries, result_count, pagination = calibre_db.get_search_results(term,
                                                                      config,
                                                                      offset,
                                                                      order,
                                                                      limit,
                                                                      *join)
    order_name = None
    try:
        order_name = order[1]
    except Exception:
        order_name = 'new'
    return render_title_template('search.html',
                                 searchterm=term,
                                 pagination=pagination,
                                 query=term,
                                 adv_searchterm=term,
                                 entries=entries,
                                 result_count=result_count,
                                 title=_(u"Search"),
                                 page="search",
                                 order=order_name)


@search.route("/ajax/suggest", methods=["GET"])
@login_required_if_no_ano
def suggest():
    q = (request.args.get('q') or '').strip()
    try:
        limit = int(request.args.get('limit') or 8)
    except ValueError:
        limit = 8
    limit = max(1, min(limit, 20))

    suggestions = []

    try:
        # Prefer Meilisearch if enabled
        if meili.is_enabled():
            ms = meili.search(q, 0, limit)
            if ms and ms.get('hits'):
                ids = meili.extract_ids(ms)
                if ids:
                    books = calibre_db.session.query(db.Books) \
                        .outerjoin(db.books_series_link, db.Books.id == db.books_series_link.c.book) \
                        .outerjoin(db.Series) \
                        .filter(calibre_db.common_filters(True)) \
                        .filter(db.Books.id.in_(ids)) \
                        .all()
                    by_id = {b.id: b for b in books}
                    ordered = [by_id[i] for i in ids if i in by_id]
                    for b in ordered:
                        suggestions.append({
                            'id': b.id,
                            'title': b.title,
                            'authors': [a.name for a in b.authors],
                            'href': url_for('web.show_book', book_id=b.id),
                            'cover': url_for('web.get_cover', book_id=b.id, resolution='sm', c=int(b.last_modified.timestamp()))
                        })
        # Fallback to SQL (or when Meili returns no hits)
        if not suggestions:
            qry = calibre_db.session.query(db.Books) 
            if q:
                term = f"%{q.lower()}%"
                qry = qry.filter(calibre_db.common_filters(True)) \
                         .filter(func.lower(db.Books.title).ilike(term)) \
                         .order_by(db.Books.timestamp.desc()) \
                         .limit(limit)
            else:
                qry = qry.filter(calibre_db.common_filters(True)) \
                         .order_by(db.Books.timestamp.desc()) \
                         .limit(limit)
            for b in qry.all():
                suggestions.append({
                    'id': b.id,
                    'title': b.title,
                    'authors': [a.name for a in b.authors],
                    'href': url_for('web.show_book', book_id=b.id),
                    'cover': url_for('web.get_cover', book_id=b.id, resolution='sm', c=int(b.last_modified.timestamp()))
                })
    except Exception as ex:
        log.error_or_exception(ex)
        # Do not fail the UI; just return empty suggestions
        suggestions = []

    return jsonify({'suggestions': suggestions})
