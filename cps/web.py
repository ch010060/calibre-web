#  This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
#    Copyright (C) 2018-2019 OzzieIsaacs, cervinko, jkrehm, bodybybuddha, ok11,
#                            andy29485, idalin, Kyosfonica, wuqi, Kennyl, lemmsh,
#                            falgh1, grunjol, csitko, ytils, xybydy, trasba, vrabe,
#                            ruben-herold, marblepebble, JackED42, SiphonSquirrel,
#                            apetresc, nanu-c, mutschler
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

import os
import base64
import json
from urllib.parse import unquote
import mimetypes
import secrets
import chardet  # dependency of requests
from collections import namedtuple
from time import perf_counter
try:
    import gevent
except ImportError:
    gevent = None

from flask import Blueprint, after_this_request, current_app, g, jsonify
from flask import request, redirect, send_from_directory, make_response, flash, abort, url_for
from flask_babel import gettext as _
from flask_babel import lazy_gettext as N_
from flask_babel import get_locale
from flask_login import login_user, login_required, current_user
from sqlalchemy.exc import IntegrityError, InvalidRequestError, OperationalError
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.expression import text, func, false, not_, and_, or_
from sqlalchemy.sql.functions import coalesce

from werkzeug.datastructures import Headers
from werkzeug.security import generate_password_hash, check_password_hash

from . import constants, logger, isoLanguages, services
from . import db, ub, config, app
from .config_sql import resolve_unrar_binary
from . import calibre_db, kobo_sync_status
from .search import render_search_results, render_adv_search_results
from .gdriveutils import getFileFromEbooksFolder, do_gdrive_download
from .helper import check_valid_domain, check_email, check_username, \
    get_book_cover, get_series_cover_thumbnail, get_download_link, send_mail, generate_random_password, \
    send_registration_mail, check_send_to_ereader, check_read_formats, tags_filters, reset_password, valid_email, \
    edit_book_read_status, send_cached_image_from_directory, IMAGE_CACHE_CONTROL, save_table_settings
from .pagination import Pagination
from .library_query import LIST_FILTERS, column_order, natural_key
from . import home_history, household
from .redirect import redirect_back
from .babel import get_available_locale
from .usermanagement import login_required_if_no_ano
from .kobo_sync_status import remove_synced_book
from .render_template import render_title_template
from .kobo_sync_status import change_archived_books
from .constants import CACHE_DIR
from .content_thumbs import content_cache_file_path, content_original_key, content_thumb_key, \
    existing_content_cache, legacy_content_original_key, legacy_content_thumb_key, read_cached_page_count, \
    write_cached_page_count, comic_page_names, PAGE_MIMETYPES, PAGE_ORDER_VERSION, archive_version, sort
from .content_thumbs import cache_file_is_current, cached_preview, can_warm_page, magick_thumbnail, preview_key, \
    publish_thumbnail, record_warmed_page, remember_preview, render_slots, source_revision, thumbnail_lock
import zipfile
import zlib
from io import BytesIO
from PIL import Image
import hashlib

from markupsafe import escape  # dependency of flask
from .services.worker import WorkerThread
from .tasks.read import TaskRead

feature_support = {
    'ldap': bool(services.ldap),
    'goodreads': bool(services.goodreads_support),
    'kobo': bool(services.kobo)
}

STATIC_CACHE_CONTROL = 'public, max-age=31536000, immutable'

try:
    from .oauth_bb import oauth_check, register_user_with_oauth, logout_oauth_user, get_oauth_status

    feature_support['oauth'] = True
except ImportError:
    feature_support['oauth'] = False
    oauth_check = {}
    register_user_with_oauth = logout_oauth_user = get_oauth_status = None

from functools import wraps


@app.before_request
def time_book_request():
    """Measure the Flask portion only. No proxy, queue or network time."""
    if request.endpoint not in ("web.books_list", "web.show_book") or request.method != "GET":
        return
    if request.endpoint == "web.books_list" and (request.view_args.get("data") != "newest"
                                                 or request.headers.get("X-Library-Prefetch")):
        return
    start = perf_counter()
    marks = request.environ["calibre.book_timing"] = []

    @after_this_request
    def finish(response):
        if (response.status_code == 200 and marks and current_user.is_authenticated
                and not current_user.is_anonymous):
            fields = ["app;dur=%.2f" % ((perf_counter() - start) * 1000)]
            previous = start
            for name, end in marks:
                fields.append("%s;dur=%.2f" % (name, (end - previous) * 1000))
                previous = end
            if "Server-Timing" in response.headers:
                fields.append(response.headers["Server-Timing"])
            response.headers["Server-Timing"] = ", ".join(fields)
        return response


def _book_phase(name):
    marks = request.environ.get("calibre.book_timing")
    if marks is not None:
        marks.append((name, perf_counter()))


@app.before_request
def prioritize_interactive_requests():
    if request.blueprint == 'search' or (request.endpoint == 'web.books_list'
                                        and request.view_args.get('data') in ('search', 'advsearch')):
        kind = 'search'
    elif request.endpoint in ('web.read_book', 'web.get_comic_book', 'web.reader_thumbnails',
                              'web.reader_next', 'web.page_thumb'):
        kind = 'reading'
    else:
        return
    if current_user.is_authenticated or config.config_anonbrowse:
        from scripts.intake_status import note_activity
        note_activity(kind)


@app.after_request
def add_security_headers(resp):
    csp = "default-src 'self'"
    csp += ''.join([' ' + host for host in config.config_trustedhosts.strip().split(',')])
    csp += " 'unsafe-inline' 'unsafe-eval'; font-src 'self' data:; img-src 'self' "
    if request.path.startswith("/author/") and config.config_use_goodreads:
        csp += "images.gr-assets.com i.gr-assets.com s.gr-assets.com"
    csp += " data:"
    if request.endpoint == "web.favorite_gallery":
        # Native preview fallback displays a verified original via an object URL.
        csp += " blob:"
    resp.headers['Content-Security-Policy'] = csp
    if request.endpoint == "edit-book.show_edit_book" or config.config_use_google_drive:
        resp.headers['Content-Security-Policy'] += " *"
    elif request.endpoint == "web.read_book":
        resp.headers['Content-Security-Policy'] += " blob:;style-src-elem 'self' blob: 'unsafe-inline';"
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['X-Frame-Options'] = 'SAMEORIGIN'
    resp.headers['X-XSS-Protection'] = '1; mode=block'
    resp.headers['Strict-Transport-Security'] = 'max-age=31536000;'
    if request.endpoint == "static" and request.args.get('q') and resp.status_code == 200:
        resp.headers['Cache-Control'] = STATIC_CACHE_CONTROL
    return resp


web = Blueprint('web', __name__)


@web.route('/creators')
@login_required_if_no_ano
def creator_directory():
    from . import creator_directory as directory
    return directory.response()


@web.route('/creators/review')
@login_required_if_no_ano
def creator_review():
    from .creator_review import queue
    return queue()


@web.route('/creators/review', methods=['POST'])
@login_required_if_no_ano
def review_creator():
    from .creator_review import submit
    return submit()


@web.route('/creators/review/<key>/<field>')
@login_required_if_no_ano
def creator_candidate(key, field):
    from .creator_review import candidate
    return candidate(key, field)


@web.route('/creators/<key>/portrait')
@login_required_if_no_ano
def creator_portrait(key):
    from . import creator_directory as directory
    return directory.portrait(key)


@web.route('/creators/<key>/banner')
@login_required_if_no_ano
def creator_banner(key):
    from . import creator_directory as directory
    return directory.portrait(key, banner=True)


@web.route('/creators/<key>/edit', methods=['POST'])
@login_required_if_no_ano
def edit_creator(key):
    from . import creator_directory as directory
    return directory.edit(key)


@web.app_context_processor
def creator_helpers():
    if request.blueprint not in ('web', 'search', 'admin'):
        return {}
    from . import creator_directory as directory
    if not directory.allowed() or not directory.location().is_file():
        return {}
    return {'directory_enabled': True, 'creator_gallery': directory.gallery,
            'creator_monogram': directory.monogram,
            'book_credit_mode': directory.book_credit_mode,
            'creator_matches': directory.matches}

log = logger.create()


# ################################### Login logic and rights management ###############################################


def download_required(f):
    @wraps(f)
    def inner(*args, **kwargs):
        if current_user.role_download():
            return f(*args, **kwargs)
        abort(403)

    return inner


def viewer_required(f):
    @wraps(f)
    def inner(*args, **kwargs):
        if current_user.role_viewer():
            return f(*args, **kwargs)
        abort(403)

    return inner


# ################################### data provider functions #########################################################


def _comic_position(user_id, book_id, fmt):
    row = home_history.latest(user_id, book_id, fmt)
    mark = ub.session.query(ub.Bookmark.bookmark_key).filter_by(
        user_id=user_id, book_id=book_id, format=fmt.upper()).scalar()
    page = int(mark) + 1 if mark and mark.isdigit() else (row.page if row else 1)
    return dict(base=home_history.version(row), page=page, visit=home_history.new_visit())


@web.route("/ajax/reading-activity/<int:book_id>/<book_format>", methods=["GET", "POST"])
@login_required
def reading_activity_api(book_id, book_format):
    from . import reading_activity
    fmt = book_format.lower()
    account = request.headers.get("X-Reader-Account") if request.method == "GET" else request.form.get("account")
    if (current_user.is_anonymous or not current_user.role_viewer() or fmt not in home_history.FORMATS
            or account != str(current_user.id)):
        abort(403)
    if not reading_activity.preferences(current_user)["enabled"]:
        abort(410)
    book = calibre_db.get_filtered_book(book_id)
    if not book or not book.uuid or request.args.get("edition") != book.uuid or not any(
            item.format.lower() == fmt for item in book.data):
        abort(404)
    revision = archive_version(_comic_archive_path(book, fmt))
    if request.method == "GET":
        from flask_wtf.csrf import generate_csrf
        response = jsonify(token=generate_csrf())
        response.headers["Cache-Control"] = "private, no-store"
        return response
    if not revision or request.form.get("revision") != revision:
        abort(412)
    settings = (getattr(current_user, "view_settings", None) or {}).get("reading_stats") or {}
    try:
        if int(request.form.get("visit", 0)) < settings.get("since", 0):
            abort(410)
    except ValueError:
        abort(422)
    return reading_activity.record(int(current_user.id), book_id, book.uuid, fmt, request.form)


@web.route("/ajax/reading-stats")
@login_required
def reading_stats_api():
    from . import reading_activity
    if current_user.is_anonymous or not current_user.role_viewer():
        abort(403)
    if request.args.get("account", str(current_user.id)) != str(current_user.id):
        abort(409)
    response = jsonify(reading_activity.summary(int(current_user.id), request.args,
                                               details=request.args.get("details") == "1"))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/reading-stats")
@login_required
def reading_stats():
    from . import reading_activity
    if current_user.is_anonymous or not current_user.role_viewer():
        abort(403)
    account = int(current_user.id)
    payload = dict(reading_activity.preferences(current_user), account=account,
                   statsUrl=url_for("web.reading_stats_api", account=account, details=1),
                   settingsUrl=url_for("web.reading_stats_settings"),
                   stats=reading_activity.summary(account, {}, details=True))
    payload["today"] = payload["stats"]["period"]["to"]
    response = make_response(render_title_template("reading_stats.html", page="reading_stats",
                                                  title=_(u"Reading statistics"), payload=payload))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/ajax/reading-stats/settings", methods=["POST"])
@login_required
def reading_stats_settings():
    from . import reading_activity
    if current_user.is_anonymous or not current_user.role_viewer():
        abort(403)
    if request.form.get("account") != str(current_user.id):
        abort(409)
    fields = [key for key in ("enabled", "guided") if key in request.form]
    if len(fields) != 1 or request.form[fields[0]] not in ("0", "1"):
        abort(400)
    key = fields[0]
    change = {key: request.form[key] == "1"}
    if key == "enabled":
        # Reject offline replays from visits that began before tracking resumed.
        change["since"] = home_history.new_visit()
    if not current_user.save_view_settings({"reading_stats": change}):
        abort(503)
    response = jsonify(reading_activity.preferences(current_user))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/ajax/bookmark/<int:book_id>/<book_format>", methods=['GET', 'POST'])
@login_required
def set_bookmark(book_id, book_format):
    fmt = book_format.lower()
    checked = request.method == "GET" or "base" in request.form
    if checked:
        if (fmt not in home_history.FORMATS or current_user.is_anonymous or not current_user.role_viewer()
                or request.values.get("account") != str(current_user.id)):
            abort(403)
        book = calibre_db.get_filtered_book(book_id)
        if not book or not any(item.format.lower() == fmt for item in book.data):
            abort(404)
        revision = archive_version(_comic_archive_path(book, fmt))
        if not revision or request.values.get("revision") != revision:
            return jsonify(error="revision"), 412
        if request.method == "GET":
            response = jsonify(_comic_position(int(current_user.id), book_id, fmt))
            response.headers["Cache-Control"] = "private, no-store"
            return response
        if "visit" not in request.form:
            abort(400)
    bookmark_key = request.form["bookmark"]
    state = None
    if fmt in home_history.FORMATS and "visit" in request.form:
        if current_user.is_anonymous or not current_user.role_viewer():
            abort(403)
        state = home_history.position(request.form)
        if not state:
            abort(400)
        if checked:
            state["base"] = request.form["base"]
            # Keep bookmarks available even when the library has no stable UUID.
            if "seen" in state and book.uuid:
                state["edition"] = [book.uuid, revision]
        else:
            book = calibre_db.get_filtered_book(book_id)
            if not book or not any(item.format.lower() == fmt for item in book.data):
                abort(404)
        bookmark_key = str(state["page"] - 1)
    elif not calibre_db.get_filtered_book(book_id, allow_show_archived=True):
        # A reader tab can outlive a book removed in the desktop library.
        abort(404)
    ub.session.query(ub.Bookmark).filter(and_(ub.Bookmark.user_id == int(current_user.id),
                                              ub.Bookmark.book_id == book_id,
                                              ub.Bookmark.format == book_format)).delete()
    if state and not home_history.save(int(current_user.id), book_id, fmt, state):
        ub.session.rollback()
        if checked:
            remote = _comic_position(int(current_user.id), book_id, fmt)
            if remote["base"] == f'{state["visit"]}:{state["sequence"]}':
                return "", 201
            return jsonify(remote), 409
        return "", 204
    if not bookmark_key:
        ub.session_commit()
        return "", 204

    l_bookmark = ub.Bookmark(user_id=current_user.id,
                             book_id=book_id,
                             format=book_format,
                             bookmark_key=bookmark_key)
    ub.session.merge(l_bookmark)
    if checked and state["finished"]:
        # Do not let a rejected last-page request mark a newer visit read.
        message = edit_book_read_status(book_id, read_status=True, from_reader=True, defer_commit=True)
        if message:
            ub.session.rollback()
            return message, 400
    if checked:
        # session_commit logs and swallows failures. Acknowledge only durable saves.
        try:
            ub.session.commit()
        except (InvalidRequestError, OperationalError, IntegrityError):
            ub.session.rollback()
            log.exception("Comic progress commit failed")
            return "", 503
        return "", 201, {"X-Comic-Finished": "1" if state["finished"] else "0"}
    else:
        ub.session_commit("Bookmark for user {} in book {} created".format(current_user.id, book_id))
    return "", 201


@web.route("/ajax/toggleread/<int:book_id>", methods=['POST'])
@login_required
def toggle_read(book_id):
    if not calibre_db.get_filtered_book(book_id, allow_show_archived=True):
        abort(404)
    ub.session_commit("Set read status")
    message = edit_book_read_status(book_id, read_status=True if request.form.get("read_status") else None,
                                    from_reader=request.args.get("from_reader") == "1")
    if message:
        return message, 400
    return message


@web.route("/ajax/togglearchived/<int:book_id>", methods=['POST'])
@login_required
def toggle_archived(book_id):
    if not calibre_db.get_filtered_book(book_id, allow_show_archived=True):
        abort(404)
    is_archived = change_archived_books(book_id, message="Book {} archive bit toggled".format(book_id))
    if is_archived:
        remove_synced_book(book_id)
    return ""


_DIRECTORIES = ("author", "download", "publisher", "series", "ratings", "formats", "language", "category")
_SORT_PAGES = _DIRECTORIES + ("newest", "all", "rated", "discover", "unread", "read", "hot", "archived",
                              "search", "advsearch", "personal-favorite", "personal-later", "personal-reading")


@web.route("/ajax/view", methods=["POST"])
@login_required_if_no_ano
def update_view():
    changes = request.get_json(silent=True)
    if not isinstance(changes, dict) or not changes:
        return "Invalid request", 400
    for page, values in changes.items():
        if page not in _DIRECTORIES or not isinstance(values, dict) or not values:
            return "Invalid request", 400
        for key, value in values.items():
            if key == "dir" and value in ("asc", "desc"):
                continue
            if page == "series" and key == "series_view" and value in ("list", "grid"):
                continue
            return "Invalid request", 400
    if not current_user.save_view_settings(changes):
        return "Could not save settings", 503
    return "1", 200


@web.route("/ajax/library-continuous", methods=["GET", "POST"])
@login_required
def library_continuous():
    if current_user.is_anonymous:
        abort(403)
    if request.args.get("account") != str(current_user.id):
        abort(409)
    if request.method == "POST":
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
            abort(400)
        if not current_user.set_view_property("library", "continuous", data["enabled"]):
            abort(503)
    response = jsonify(enabled=current_user.get_view_property("library", "continuous") is not False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/ajax/getcomic/<int:book_id>/<book_format>/<int:page>")
@login_required_if_no_ano
@viewer_required
def get_comic_book(book_id, book_format, page):
    book = calibre_db.get_filtered_book(book_id)
    if not book:
        abort(404)
    entry = request.headers.get("X-Comic-Entry")
    try:
        names, extract = _open_comic_archive(book, book_format.lower())
        # The browser may sort filenames differently. Only match known image entries.
        if entry is not None:
            page = names.index(unquote(entry))
        name = names[page]
        raw = extract(page)
    except Exception as ex:
        log.debug("Cannot read comic page %s of book %s: %s", page, book_id, ex)
        abort(404)
    mime = PAGE_MIMETYPES[name.rpartition('.')[-1].lower()]
    if entry is not None:
        response = make_response(raw)
        response.mimetype = mime
    else:
        content = "data:{};base64,{}".format(mime, base64.b64encode(raw).decode("ascii"))
        response = jsonify(name=name, page=page, last=len(names) - 1, content=content)
    response.headers["Cache-Control"] = "private, no-store"
    response.vary.add("X-Comic-Entry")
    return response


# ################################### Typeahead ##################################################################


@web.route("/get_authors_json", methods=['GET'])
@login_required_if_no_ano
def get_authors_json():
    return calibre_db.get_typeahead(db.Authors, request.args.get('q'), ('|', ','))


@web.route("/get_publishers_json", methods=['GET'])
@login_required_if_no_ano
def get_publishers_json():
    return calibre_db.get_typeahead(db.Publishers, request.args.get('q'), ('|', ','))


@web.route("/get_tags_json", methods=['GET'])
@login_required_if_no_ano
def get_tags_json():
    return calibre_db.get_typeahead(db.Tags, request.args.get('q'), tag_filter=tags_filters())


@web.route("/get_series_json", methods=['GET'])
@login_required_if_no_ano
def get_series_json():
    return calibre_db.get_typeahead(db.Series, request.args.get('q'))


@web.route("/get_languages_json", methods=['GET'])
@login_required_if_no_ano
def get_languages_json():
    query = (request.args.get('q') or '').lower()
    language_names = isoLanguages.get_language_names(get_locale())
    entries_start = [s for key, s in language_names.items() if s.lower().startswith(query.lower())]
    if len(entries_start) < 5:
        entries = [s for key, s in language_names.items() if query in s.lower()]
        entries_start.extend(entries[0:(5 - len(entries_start))])
        entries_start = list(set(entries_start))
    json_dumps = json.dumps([dict(name=r) for r in entries_start[0:5]])
    return json_dumps


@web.route("/get_matching_tags", methods=['GET'])
@login_required_if_no_ano
def get_matching_tags():
    tag_dict = {'tags': []}
    q = calibre_db.session.query(db.Books).filter(calibre_db.common_filters(True))
    calibre_db.session.connection().connection.connection.create_function("lower", 1, db.lcase)
    author_input = request.args.get('author_name') or ''
    title_input = request.args.get('book_title') or ''
    include_tag_inputs = request.args.getlist('include_tag') or ''
    exclude_tag_inputs = request.args.getlist('exclude_tag') or ''
    q = q.filter(db.Books.authors.any(func.lower(db.Authors.name).ilike("%" + author_input + "%")),
                 func.lower(db.Books.title).ilike("%" + title_input + "%"))
    if len(include_tag_inputs) > 0:
        for tag in include_tag_inputs:
            q = q.filter(db.Books.tags.any(db.Tags.id == tag))
    if len(exclude_tag_inputs) > 0:
        for tag in exclude_tag_inputs:
            q = q.filter(not_(db.Books.tags.any(db.Tags.id == tag)))
    for book in q:
        for tag in book.tags:
            if tag.id not in tag_dict['tags']:
                tag_dict['tags'].append(tag.id)
    json_dumps = json.dumps(tag_dict)
    return json_dumps


# --------------- Comic content thumbnails (page previews) ---------------

def _open_comic_archive(book, fmt):
    # find matching stored format
    data_name = None
    for bf in book.data:
        if bf.format.lower() == fmt:
            data_name = bf.name
            break
    if not data_name:
        # allow zip/rar/tar alias
        alias = {"cbz": "zip", "cbr": "rar", "cbt": "tar"}.get(fmt)
        if alias:
            for bf in book.data:
                if bf.format.lower() == alias:
                    data_name = bf.name
                    fmt = alias
                    break
    if not data_name:
        return [], None
    cbr_file = os.path.join(config.config_calibre_dir, book.path, data_name) + "." + fmt
    if fmt in ("cbr", "rar"):
        try:
            import rarfile  # pylint: disable=import-outside-toplevel
            rarfile.UNRAR_TOOL = resolve_unrar_binary(config.config_rarfile_location)
            rf = rarfile.RarFile(cbr_file)
            names = comic_page_names(rf.namelist())
            def extract(i):
                return rf.read(names[i])
            return names, extract
        except Exception:
            return [], None
    elif fmt in ("cbz", "zip"):
        zf = zipfile.ZipFile(cbr_file)
        names = comic_page_names(zf.namelist())
        def extract(i):
            return zf.read(names[i])
        return names, extract
    elif fmt in ("cbt", "tar"):
        import tarfile  # pylint: disable=import-outside-toplevel
        tf = tarfile.TarFile(cbr_file)
        names = comic_page_names(tf.getnames())
        def extract(i):
            f = tf.extractfile(names[i])
            return f.read() if f else b''
        return names, extract
    return [], None


def _comic_archive_path(book, fmt):
    if not getattr(book, "data", None):
        return None
    data_name = None
    for bf in book.data:
        if bf.format.lower() == fmt:
            data_name = bf.name
            break
    if not data_name:
        alias = {"cbz": "zip", "cbr": "rar", "cbt": "tar"}.get(fmt)
        if alias:
            for bf in book.data:
                if bf.format.lower() == alias:
                    data_name = bf.name
                    fmt = alias
                    break
    if not data_name:
        return None
    return os.path.join(config.config_calibre_dir, book.path, data_name) + "." + fmt


def _first_reader_format(entry):
    fmts = [f.format.lower() for f in entry.data]
    for cand in ("cbz", "zip", "cbr", "rar", "cbt", "tar"):
        if cand in fmts:
            return cand
    return None


def _preview_response(data, mimetype):
    response = make_response(data)
    response.mimetype = mimetype
    response.headers['Cache-Control'] = IMAGE_CACHE_CONTROL
    return response


def _resize_content(raw, width, ext):
    if ext == 'avif':
        return magick_thumbnail(raw, width, avif=True), 'image/webp'
    try:
        with Image.open(BytesIO(raw)) as source:
            image = source.convert('RGB')
        height = max(1, int(image.height * (width / float(image.width))))
        output = BytesIO()
        image.resize((width, height), Image.LANCZOS).save(output, format='JPEG', quality=80, optimize=True)
        return output.getvalue(), 'image/jpeg'
    except Exception:
        return magick_thumbnail(raw, width, avif=False), 'image/jpeg'


def _render_content_thumbnail(fs, book_id, page, thumb_width, archive_path, preview, ext, extract,
                              revision=None):
    """Run only archive and image work here. Flask and ORM state stay on the request thread."""
    with thumbnail_lock(book_id, page, thumb_width):
        hit = cached_preview(preview)
        if hit:
            return hit
        path = raw = None
        try:
            if thumb_width == 160:
                target = content_thumb_key(book_id, page, thumb_width, ext)
                path = content_cache_file_path(fs, book_id, target)
                if cache_file_is_current(path, archive_path):
                    with open(path, 'rb') as cached:
                        return cached.read(), 'image/webp' if ext == 'avif' else 'image/jpeg'
            key = content_original_key(book_id, page, ext)
            legacy_key = legacy_content_original_key(book_id, page, ext)
            _, _, original = existing_content_cache(fs, book_id, key, legacy_key, archive_path)
            if original:
                with open(original, 'rb') as source:
                    raw = source.read()
        except OSError as ex:
            log.debug('Cannot read thumbnail cache: %s', ex)
        with render_slots:
            from_cache = raw is not None
            if not from_cache:
                raw = extract(page - 1)
            try:
                data, mimetype = _resize_content(raw, thumb_width, ext)
            except Exception as ex:
                log.debug('Cannot resize page %s of book %s: %s', page, book_id, ex)
                # A damaged cached source must not replace the actual archive page.
                # A missing MIME type signals an original requiring viewer checks.
                return (extract(page - 1) if from_cache else raw), None
            if revision is not None and source_revision(archive_path) != revision:
                raise OSError('Archive changed during thumbnail generation')
            if path:
                try:
                    if can_warm_page(path, revision):
                        publish_thumbnail(path, data, archive_path if revision is not None else None, revision)
                        record_warmed_page(path, archive_path, revision)
                except OSError as ex:
                    log.debug('Cannot store thumbnail: %s', ex)
            else:
                remember_preview(preview, data, mimetype)
            return data, mimetype


def _send_cached_content_thumbnail_if_available(cache, book_id, page, thumb_width, archive_path):
    probes = (
        ('avif', 'image/webp'),
        ('jpg', 'image/jpeg'),
    )
    for source_ext, mimetype in probes:
        key = content_thumb_key(book_id, page, thumb_width, source_ext)
        legacy_key = legacy_content_thumb_key(book_id, page, thumb_width, source_ext)
        found_key, found_dir, path = existing_content_cache(cache, book_id, key, legacy_key, archive_path)
        if found_key:
            return send_cached_image_from_directory(
                found_dir,
                found_key,
                mimetype=mimetype
            )
    return None


def _spread_archive(book, fmt):
    """Bind page offsets to this user's copy of this particular archive."""
    if fmt not in ("cbz", "cbr", "cbt") or not current_user.is_authenticated or current_user.is_anonymous:
        return None
    path = _comic_archive_path(book, fmt)
    if not path:
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    identity = (current_user.id, book.id, book.uuid, fmt, stat.st_mtime_ns, stat.st_size)
    return hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()


def _spread_key(book_id, fmt):
    return dict(user_id=int(current_user.id), book_id=book_id, format=fmt)


def _reader_spread_config(book, fmt):
    archive = _spread_archive(book, fmt)
    if not archive:
        return None
    model = ub.ComicSpread
    row = ub.session.query(model.archive, model.version, model.rule).filter_by(**_spread_key(book.id, fmt)).first()
    return {
        "url": url_for("web.set_reader_spread", book_id=book.id, book_format=fmt),
        "revision": "{}:{}".format(archive, row.version if row else 0),
        "rule": row.rule if row and row.archive == archive else None,
    }


def _valid_spread_rule(rule):
    if rule is None:
        return True
    if not isinstance(rule, dict) or set(rule) != {"first", "cuts"}:
        return False
    if type(rule["first"]) is not int or rule["first"] not in (1, 2):
        return False
    cuts = rule["cuts"]
    return (isinstance(cuts, list) and len(cuts) <= 512
            and all(type(n) is int and 2 <= n <= 2147483647 for n in cuts)
            and cuts == sorted(set(cuts)))


@web.route("/ajax/reader_spread/<int:book_id>/<book_format>", methods=["POST"])
@login_required
@viewer_required
def set_reader_spread(book_id, book_format):
    book = calibre_db.get_filtered_book(book_id)
    fmt = book_format.lower()
    archive = _spread_archive(book, fmt) if book else None
    if not archive:
        abort(404)
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "rule" not in body or not _valid_spread_rule(body["rule"]):
        abort(400)
    revision = body.get("revision")
    if not isinstance(revision, str):
        abort(400)
    stamp, _, number = revision.partition(":")
    if stamp != archive or not number.isascii() or not number.isdigit() or len(number) > 18:
        abort(409)

    # Only the browser holding the latest revision can change the rule.
    # Keep a version even on reset so older open tabs cannot restore it.
    version = int(number)
    table = ub.ComicSpread.__table__
    key = _spread_key(book_id, fmt)
    changes = dict(archive=archive, version=version + 1, rule=body["rule"])
    try:
        with ub.session.get_bind().begin() as connection:
            if version:
                where = and_(table.c.version == version, *(table.c[k] == v for k, v in key.items()))
                if not connection.execute(table.update().where(where).values(**changes)).rowcount:
                    abort(409)
            else:
                connection.execute(table.insert().values(**key, **changes))
    except IntegrityError:
        abort(409)
    return jsonify(rule=body["rule"], revision="{}:{}".format(archive, version + 1))


@web.route("/ajax/page-favorites/<int:book_id>/<book_format>", methods=["GET", "POST"])
@login_required
@viewer_required
def page_favorites_api(book_id, book_format):
    from . import page_favorites
    return page_favorites.book_state(book_id, book_format.lower())


@web.route("/ajax/reader-preferences", methods=["POST"])
@login_required
@viewer_required
def reader_preferences_api():
    from . import reader_preferences
    return reader_preferences.action()


@web.route("/page-favorites")
@login_required
@viewer_required
def favorite_gallery():
    from . import page_gallery
    response = make_response(render_title_template(
        'page_favorites.html', payload=page_gallery.gallery_payload(),
        page='page_favorites', collection_nav="pages", title=_(u"Favorite pages")))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/ajax/page-favorites/thumb/<int:favorite_id>")
@login_required
@viewer_required
def favorite_thumb(favorite_id):
    from . import page_gallery
    return page_gallery.media(favorite_id)


@web.route("/ajax/page-favorites/original/<int:favorite_id>")
@login_required
@viewer_required
def favorite_original(favorite_id):
    from . import page_gallery
    return page_gallery.media(favorite_id, original=True)


@web.route("/ajax/page-favorites/remove", methods=["POST"])
@login_required
@viewer_required
def remove_favorite_page():
    from . import page_gallery
    return page_gallery.remove()


@web.route("/ajax/page-favorites/undo", methods=["POST"])
@login_required
@viewer_required
def undo_favorite_page():
    from . import page_gallery
    return page_gallery.restore()


@web.route("/ajax/reader_thumbnails/<int:book_id>/<book_format>")
@login_required_if_no_ano
@viewer_required
def reader_thumbnails(book_id, book_format):
    """Resolve the gallery's page order once, then serve only existing 160px thumbnails."""
    if not config.config_content_thumbs_enabled:
        abort(404)
    book = calibre_db.get_filtered_book(book_id)
    # The disk cache belongs to the gallery's preferred format only.
    if not book or _first_reader_format(book) != book_format:
        abort(404)
    path = _comic_archive_path(book, book_format)
    try:
        version = archive_version(path)
        if not version:
            return "", 204
        revision = '{}-{}'.format(PAGE_ORDER_VERSION, version)
        if "page" not in request.args:
            names, _extract = _open_comic_archive(book, book_format)
            if not names or len(set(names)) != len(names):
                return "", 204
            response = jsonify(names=names, revision=revision)
            response.headers["Cache-Control"] = "private, no-store"
            return response
        page = request.args.get("page", 0, type=int)
        if page < 1 or request.args.get("v") != revision:
            abort(404)
        from .fs import FileSystem
        hit = _send_cached_content_thumbnail_if_available(FileSystem(), book_id, page, 160, path)
        if hit and archive_version(path) != version:
            hit.close()
            abort(404)
        return hit if hit else ("", 204)
    except (OSError, zipfile.BadZipFile) as ex:
        log.debug("Cannot access reader thumbnails for book %s: %s", book_id, ex)
        return "", 204


@web.route("/ajax/page_count/<int:book_id>")
@login_required_if_no_ano
def page_count(book_id):
    if not config.config_content_thumbs_enabled:
        abort(404)
    book = calibre_db.get_filtered_book(book_id, allow_show_archived=True)
    if not book:
        abort(404)
    fmt = _first_reader_format(book)
    if not fmt:
        return jsonify({"count": 0})
    from .fs import FileSystem
    fs = FileSystem()
    archive_path = _comic_archive_path(book, fmt)
    cached_count = read_cached_page_count(fs, book_id, archive_path)
    # Older versions cached zero when the optional RAR reader was unavailable.
    if cached_count is not None and (cached_count > 0 or fmt not in ("cbr", "rar")):
        return jsonify({"count": cached_count})
    source = archive_path if archive_path and os.path.isfile(archive_path) else None
    revision = source_revision(source) if source else None
    names, extract = _open_comic_archive(book, fmt)
    if extract is None:
        return jsonify({"count": 0})
    count = len(names)
    try:
        write_cached_page_count(fs, book_id, count, source, revision, on_demand=True)
    except Exception as ex:
        log.debug('Error writing content page count cache for book %s: %s', book_id, ex)
    return jsonify({"count": count})


def _warm_original(book, fmt, page):
    """Bound speculative work before reading or inflating the original image."""
    path = _comic_archive_path(book, fmt)
    revision = request.args.get("warm")
    if (fmt != "cbz" or not revision or current_user.is_anonymous
            or request.args.get("account") != str(current_user.id)
            or revision != archive_version(path)):
        abort(404)
    try:
        with zipfile.ZipFile(path) as archive:
            # Warm the reader's numeric order even without optional natsort.
            # Leave gallery/thumbnail page numbers intact. The reader checks
            # CRC and size in case its Intl.Collator orders a name differently.
            images = [entry for entry in archive.infolist()
                      if entry.filename.rpartition(".")[-1].lower() in PAGE_MIMETYPES
                      and not entry.filename.lower().startswith("__macosx/")
                      and not any(part.startswith("._") for part in entry.filename.split("/"))]
            images.sort(key=lambda entry: natural_key(entry.filename))
            info = images[page - 1]
            max_page = 8 * 1024 * 1024
            remaining = request.args.get("remaining", max_page, type=int)
            if max(info.compress_size, info.file_size) > max_page or info.file_size > remaining:
                return "", 204, {"Cache-Control": "no-store"}
            raw = archive.read(info)
    except (OSError, IndexError, KeyError, RuntimeError, EOFError, zlib.error, zipfile.BadZipFile):
        abort(404)
    if revision != archive_version(path):
        abort(404)
    response = make_response(raw)
    response.mimetype = PAGE_MIMETYPES[info.filename.rpartition('.')[-1].lower()]
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Comic-CRC32"] = str(info.CRC)
    response.headers["X-Comic-Offset"] = str(info.header_offset)
    return response


@web.route("/ajax/page_original/<int:book_id>/<int:page>")
@login_required_if_no_ano
@viewer_required
def page_original(book_id, page, original=None):
    """Send one gallery page as stored, without resizing or populating the thumbnail cache."""
    if not config.config_content_thumbs_enabled or page < 1:
        abort(404)
    book = calibre_db.get_filtered_book(book_id)
    fmt = _first_reader_format(book) if book else None
    if not fmt:
        abort(404)
    if original is None and "warm" in request.args:
        return _warm_original(book, fmt, page)
    if original is not None:
        archive_path, filename, raw = original
        if archive_path != _comic_archive_path(book, fmt):
            abort(404)
    else:
        try:
            names, extract = _open_comic_archive(book, fmt)
            filename = names[page - 1]
            raw = extract(page - 1)
        except Exception as ex:
            log.debug('Cannot read original page %s of book %s: %s', page, book_id, ex)
            abort(404)
    response = make_response(raw)
    response.mimetype = PAGE_MIMETYPES[filename.rpartition('.')[-1].lower()]
    response.headers['Cache-Control'] = 'private, max-age=3600'
    return response


@web.route("/ajax/page_thumb/<int:book_id>/<int:page>")
@login_required_if_no_ano
def page_thumb(book_id, page):
    if not config.config_content_thumbs_enabled:
        abort(404)
    # A delayed gallery retry can outlive its login or archive revision.
    retry_account = request.args.get("account")
    if retry_account is not None and retry_account != str(current_user.id):
        abort(404)
    book = calibre_db.get_filtered_book(book_id, allow_show_archived=True)
    if not book:
        abort(404)
    try:
        thumb_width = int(request.args.get('w', 160))
    except Exception:
        thumb_width = 160
    thumb_width = max(40, min(512, thumb_width))
    fmt = _first_reader_format(book)
    if not fmt or page < 1:
        abort(404)
    archive_path = _comic_archive_path(book, fmt)
    if retry_account is not None:
        version = archive_version(archive_path)
        if not version or request.args.get("c") != f"{version}-{PAGE_ORDER_VERSION}":
            abort(404)
    response = _page_thumbnail_response(book_id, page, thumb_width, archive_path, book, fmt)
    if retry_account is not None and archive_version(archive_path) != version:
        response.close()
        abort(404)
    return response


def _page_thumbnail_response(book_id, page, thumb_width, archive_path, book, fmt):
    from .fs import FileSystem
    preview = preview_key(archive_path, book_id, page, thumb_width)
    hit = cached_preview(preview)
    if hit:
        return _preview_response(*hit)
    fs = FileSystem()
    try:
        cached_thumb = _send_cached_content_thumbnail_if_available(fs, book_id, page, thumb_width, archive_path)
        if cached_thumb:
            return cached_thumb
    except OSError as ex:
        log.debug('Cannot open thumbnail cache: %s', ex)
    try:
        revision = source_revision(archive_path)
        names, extract = _open_comic_archive(book, fmt)
        ext = names[page - 1].rpartition('.')[-1].lower()
        args = (fs, book_id, page, thumb_width, archive_path, preview, ext, extract, revision)
        # subprocess.run blocks the gevent hub, including unrelated reader requests.
        if gevent and isinstance(gevent.getcurrent(), gevent.Greenlet):
            result = gevent.get_hub().threadpool.apply(_render_content_thumbnail, args)
        else:
            result = _render_content_thumbnail(*args)
    except Exception as ex:
        log.debug('Cannot preview page %s of book %s: %s', page, book_id, ex)
        abort(404)
    # A failed resize must obey the same permissions and caching as Shift preview.
    data, mimetype = result
    if mimetype is None:
        return page_original(book_id, page, original=(archive_path, names[page - 1], data))
    return _preview_response(data, mimetype)


def generate_char_list(entries): # data_colum, db_link):
    char_list = list()
    for entry in entries:
        upper_char = entry[0].name[0].upper()
        if upper_char not in char_list:
            char_list.append(upper_char)
    return char_list


def query_char_list(data_colum, db_link):
    results = (calibre_db.session.query(func.upper(func.substr(data_colum, 1, 1)).label('char'))
            .join(db_link).join(db.Books).filter(calibre_db.common_filters())
            .group_by(func.upper(func.substr(data_colum, 1, 1))).all())
    return results


_REPLAY_ORDERS = frozenset(("new", "old", "pubnew", "pubold", "abc", "zyx", "authaz", "authza",
                            "circleasc", "circledesc", "seriesasc", "seriesdesc", "ratingasc",
                            "ratingdesc", "readasc", "readdesc"))
_PAGED_LIBRARY = frozenset(("newest", "all", "category", "author", "publisher", "series",
                            "personal-favorite", "personal-later", "personal-reading", "smart",
                            "read", "unread"))
_STREAM_LISTS = frozenset(("rated", "ratings", "formats", "language", "archived", "download", "hot"))


def get_sort_function(sort_param, data):
    order = [db.Books.timestamp.desc()]
    stored = current_user.get_view_property(data, 'stored') if data in _SORT_PAGES else None
    # Replaying a history entry must neither reinterpret "stored" after a
    # sort change nor save the previous order over the user's latest choice.
    replay = request.headers.get("X-Library-Restore-Order") if request.endpoint == "web.books_list" else None
    if replay in _REPLAY_ORDERS or (data == "hot" and replay in ("hotasc", "hotdesc")):
        sort_param = replay
    elif sort_param == 'stored':
        sort_param = stored or ('abc' if data == 'author' else 'new')
    elif data in _SORT_PAGES and sort_param != stored:
        current_user.set_view_property(data, 'stored', sort_param)
    if sort_param == 'pubnew':
        order = [db.Books.pubdate.desc()]
    if sort_param == 'pubold':
        order = [db.Books.pubdate]
    columns = column_order(calibre_db.session, sort_param, config.config_read_column)
    if columns:
        return columns, sort_param
    if sort_param == 'new':
        order = [db.Books.timestamp.desc()]
    if sort_param == 'old':
        order = [db.Books.timestamp]
    if sort_param == 'random':
        order = [func.random()]
    if sort_param is None:
        sort_param = "new"
    if (data in _PAGED_LIBRARY or data in _STREAM_LISTS) and sort_param in ("new", "old", "pubnew", "pubold"):
        # Stable boundaries when many books share the same import or publication date.
        order.append(db.Books.id)
    return order, sort_param


def render_books_list(data, sort_param, book_id, page):
    if data == "smart":
        from . import shelf_center
        return shelf_center.render_smart(book_id, page, sort_param)
    if data in ("personal-favorite", "personal-later", "personal-reading"):
        if not current_user.is_authenticated or current_user.is_anonymous:
            abort(403)
        return _personal_list(data, page, get_sort_function(sort_param, data))
    order = get_sort_function(sort_param, data)
    if data == "rated":
        return render_rated_books(page, book_id, order=order)
    elif data == "discover":
        return render_discover_books(book_id)
    elif data == "unread":
        return render_read_books(page, False, order=order)
    elif data == "read":
        return render_read_books(page, True, order=order)
    elif data == "hot":
        return render_hot_books(page, order)
    elif data == "download":
        return render_downloaded_books(page, order, book_id)
    elif data == "author":
        return render_author_books(page, book_id, order)
    elif data == "publisher":
        return render_publisher_books(page, book_id, order)
    elif data == "series":
        return render_series_books(page, book_id, order)
    elif data == "ratings":
        return render_ratings_books(page, book_id, order)
    elif data == "formats":
        return render_formats_books(page, book_id, order)
    elif data == "category":
        return render_category_books(page, book_id, order)
    elif data == "language":
        return render_language_books(page, book_id, order)
    elif data == "archived":
        return render_archived_books(page, order)
    elif data == "search":
        term = (request.args.get('query') or '')
        offset = int(int(config.config_books_per_page) * (page - 1))
        return render_search_results(term, offset, order, config.config_books_per_page)
    elif data == "advsearch":
        from .search import search_snapshot
        term = search_snapshot()
        offset = int(int(config.config_books_per_page) * (page - 1))
        return render_adv_search_results(term, offset, order, config.config_books_per_page)
    else:
        website = data or "newest"
        # CaliBlur hides the discovery row. Sampling it also prevents in-place navigation.
        blur_latest = website == "newest" and g.get("current_theme") == 1
        entries, random, pagination = calibre_db.fill_indexpage(page, 0, db.Books, True, order[0],
                                                                True, config.config_read_column,
                                                                refresh_rows=website == "newest",
                                                                include_random=not blur_latest)
        _book_phase("query")
        # Only the two unfiltered sidebar links may negotiate row reuse.
        # Always resolve saved sorting and run the authorized query first.
        if (data == "newest" and page == 1 and sort_param in ("stored", "new")
                and order[1] == "new" and 0 < len(entries) <= 100 and not request.args
                and request.endpoint == "web.books_list" and request.headers.get("X-Library-Rows")
                and not request.headers.get("X-Library-Prefetch")
                and not request.headers.get("X-Library-Restore-Order")
                and blur_latest and current_user.is_authenticated and not current_user.is_anonymous):
            from .library_revisit import render_latest
            return render_latest(entries, pagination, _(u"Books"))
        result = render_title_template('index.html', random=random, entries=entries, pagination=pagination,
                                     title=_(u"Books"), page=website, order=order[1])
        _book_phase("render")
        return result


def _personal_list(data, page, order):
    """Use the library query for permissions, full-list filters and natural sorting."""
    from sqlalchemy import case
    from . import personal_shelves

    zh = current_user.locale in ("zh_Hant_TW", "zh_TW", "zh-Hant-TW")
    titles = {
        "personal-favorite": "我的最愛" if zh else _("Favorites"),
        "personal-later": "想讀" if zh else _("Want to read"),
        "personal-reading": "繼續閱讀" if zh else _("Continue reading"),
    }
    fields, sort = order
    joins = ()
    if data == "personal-reading":
        keys = personal_shelves.reading_ids()
        predicate = db.Books.id.in_(keys)
        if keys and sort in ("new", "old"):
            rank = case({key: pos for pos, key in enumerate(keys)}, value=db.Books.id)
            fields = [rank if sort == "new" else rank.desc()]
    else:
        model = ub.PersonalShelf
        stamp = model.favorite_at if data == "personal-favorite" else model.later_at
        joins = (model, and_(model.book_id == db.Books.id, model.user_id == current_user.id))
        predicate = stamp.isnot(None)
        if sort in ("new", "old"):
            fields = [stamp.desc(), db.Books.id.desc()] if sort == "new" else [stamp, db.Books.id]
    entries, _random, pagination = calibre_db.fill_indexpage(
        page, 0, db.Books, predicate, fields, True, config.config_read_column, *joins)
    if pagination and page > max(1, pagination.pages):
        # Removing the final entry on a page can invalidate a filtered shelf URL.
        filters = {key: request.args[key] for key in LIST_FILTERS if key in request.args}
        response = redirect(url_for("web.books_list", data=data, sort_param=sort,
                                    book_id=1, page=max(1, pagination.pages), **filters))
    else:
        response = make_response(render_title_template(
            "index.html", entries=entries, random=[], pagination=pagination,
            title=titles[data], page=data, order=sort))
    response.headers["Cache-Control"] = "private, no-store"
    return response


def render_rated_books(page, book_id, order):
    if current_user.check_visibility(constants.SIDEBAR_BEST_RATED):
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db.Books.ratings.any(db.Ratings.rating > 9),
                                                                order[0],
                                                                True, config.config_read_column)

        return render_title_template('index.html', random=random, entries=entries, pagination=pagination,
                                     id=book_id, title=_(u"Top Rated Books"), page="rated", order=order[1])
    else:
        abort(404)


def render_discover_books(book_id):
    if current_user.check_visibility(constants.SIDEBAR_RANDOM):
        entries, __, ___ = calibre_db.fill_indexpage(1, 0, db.Books, True, [func.randomblob(2)],
                                                            join_archive_read=True,
                                                            config_read_column=config.config_read_column)
        pagination = Pagination(1, config.config_books_per_page, config.config_books_per_page)
        return render_title_template('index.html', random=false(), entries=entries, pagination=pagination, id=book_id,
                                     title=_(u"Discover (Random Books)"), page="discover")
    else:
        abort(404)


def render_hot_books(page, order):
    if current_user.check_visibility(constants.SIDEBAR_HOT):
        sort_param = "hotasc" if order[1] == "hotasc" else "hotdesc"
        # Filter the complete ranking before pagination. A filtered-out book
        # must never be mistaken for a deleted download.
        ranked = (calibre_db.session.query(ub.Downloads.book_id, func.count().label("downloads"))
                  .group_by(ub.Downloads.book_id).subquery())
        by_count = ranked.c.downloads.asc() if sort_param == "hotasc" else ranked.c.downloads.desc()
        entries, random, pagination = calibre_db.fill_indexpage(
            page, 0, db.Books, ranked.c.book_id.isnot(None), [by_count, db.Books.id],
            True, config.config_read_column, ranked, db.Books.id == ranked.c.book_id)
        return render_title_template('index.html', random=random, entries=entries, pagination=pagination,
                                     title=_(u"Hot Books (Most Downloaded)"), page="hot", order=sort_param)
    else:
        abort(404)


def render_downloaded_books(page, order, user_id):
    if current_user.role_admin():
        user_id = int(user_id)
    else:
        user_id = current_user.id
    if current_user.check_visibility(constants.SIDEBAR_DOWNLOAD):
        downloads = calibre_db.session.query(ub.Downloads.book_id).filter(ub.Downloads.user_id == user_id)
        entries, random, pagination = calibre_db.fill_indexpage(page,
                                                            0,
                                                            db.Books,
                                                            db.Books.id.in_(downloads),
                                                            order[0],
                                                            True, config.config_read_column)
        user = ub.session.query(ub.User).filter(ub.User.id == user_id).first()
        return render_title_template('index.html',
                                     random=random,
                                     entries=entries,
                                     pagination=pagination,
                                     id=user_id,
                                     title=_(u"Downloaded books by %(user)s", user=user.name),
                                     page="download",
                                     order=order[1])
    else:
        abort(404)


def render_author_books(page, author_id, order):
    from . import creator_identity, smart_filters
    exact = db.Authors.id == author_id
    original = db.Books.authors.any(exact)
    aliases = creator_identity.author_book_ids(author_id)
    # A visible relative must never expose the name of a restricted author ID.
    if aliases and not calibre_db.session.query(db.Books.id).filter(calibre_db.common_filters(), original).first():
        aliases = ()
    match = smart_filters.author_condition(original, exact, aliases)
    entries, __, pagination = calibre_db.fill_indexpage(page, 0, db.Books, match, order[0],
                                                       True, config.config_read_column)
    # A background request must not flash, redirect or call Goodreads.
    if g.get("prefetch_covers"):
        return render_title_template("author.html", entries=entries, page="author", order=order[1])
    if g.get("prefetch_page") and not entries:
        return "", 204
    if not entries and not (calibre_db.session.query(db.Books.id)
                            .filter(calibre_db.common_filters(), match)
                            .first()):
        flash(_(u"Oops! Selected book title is unavailable. File does not exist or is not accessible"),
              category="error")
        return redirect(url_for("web.index"))
    if constants.sqlalchemy_version2:
        author = calibre_db.session.get(db.Authors, author_id)
    else:
        author = calibre_db.session.query(db.Authors).get(author_id)
    author_name = author.name.replace('|', ',')

    author_info = None
    other_books = []
    if not g.get("prefetch_page") and services.goodreads_support and config.config_use_goodreads:
        author_info = services.goodreads_support.get_author_info(author_name)
        book_entries = [entry.Books for entry in entries]
        other_books = services.goodreads_support.get_other_books(author_info, book_entries)
    return render_title_template('author.html', entries=entries, pagination=pagination, id=author_id,
                                 title=_(u"Author: %(name)s", name=author_name), author=author_info,
                                 other_books=other_books, page="author", order=order[1])


def render_publisher_books(page, book_id, order):
    if book_id == '-1':
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db.Publishers.name == None,
                                                                order[0],
                                                                True, config.config_read_column,
                                                                db.books_publishers_link,
                                                                db.Books.id == db.books_publishers_link.c.book,
                                                                db.Publishers)
        publisher = _("None")
    else:
        publisher = calibre_db.session.query(db.Publishers).filter(db.Publishers.id == book_id).first()
        if publisher:
            entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                    db.Books,
                                                                    db.Books.publishers.any(
                                                                        db.Publishers.id == book_id),
                                                                    order[0],
                                                                    True, config.config_read_column)
            publisher = publisher.name
        else:
            abort(404)

    return render_title_template('index.html', random=random, entries=entries, pagination=pagination, id=book_id,
                                 title=_(u"Publisher: %(name)s", name=publisher),
                                 page="publisher",
                                 order=order[1])


def render_series_books(page, book_id, order):
    if book_id == '-1':
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db.Series.name == None,
                                                                order[0],
                                                                True, config.config_read_column,
                                                                db.books_series_link,
                                                                db.Books.id == db.books_series_link.c.book,
                                                                db.Series)
        series_name = _("None")
    else:
        series_name = calibre_db.session.query(db.Series).filter(db.Series.id == book_id).first()
        if series_name:
            entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                    db.Books,
                                                                    db.Books.series.any(db.Series.id == book_id),
                                                                    order[0],
                                                                    True, config.config_read_column)
            series_name = series_name.name
        else:
            abort(404)
    return render_title_template('index.html', random=random, pagination=pagination, entries=entries, id=book_id,
                                 title=_(u"Series: %(serie)s", serie=series_name), page="series", order=order[1])


def render_ratings_books(page, book_id, order):
    if book_id == '-1':
        db_filter = ~db.Books.ratings.any(db.Ratings.rating > 0)
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db_filter,
                                                                order[0],
                                                                True, config.config_read_column)
        title = _(u"Rating: None")
        rating = -1
    else:
        name = calibre_db.session.query(db.Ratings).filter(db.Ratings.id == book_id).first()
        if name is None:
            abort(404)
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db.Books.ratings.any(db.Ratings.id == book_id),
                                                                order[0],
                                                                True, config.config_read_column)
        title = _(u"Rating: %(rating)s stars", rating=int(name.rating / 2))
        rating = name.rating
    if title and rating <= 10:
        return render_title_template('index.html', random=random, pagination=pagination, entries=entries, id=book_id,
                                     title=title, page="ratings", order=order[1])
    else:
        abort(404)


def render_formats_books(page, book_id, order):
    name = calibre_db.session.query(db.Data).filter(db.Data.format == book_id.upper()).first()
    if name:
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db.Books.data.any(db.Data.format == book_id.upper()),
                                                                order[0],
                                                                True, config.config_read_column)
        return render_title_template('index.html', random=random, pagination=pagination, entries=entries, id=book_id,
                                     title=_(u"File format: %(format)s", format=name.format),
                                     page="formats",
                                     order=order[1])
    else:
        abort(404)


def render_category_books(page, book_id, order):
    if book_id == '-1':
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db.Tags.name == None,
                                                                order[0],
                                                                True, config.config_read_column,
                                                                db.books_tags_link,
                                                                db.Books.id == db.books_tags_link.c.book,
                                                                db.Tags)
        tagsname = _("None")
    else:
        tagsname = calibre_db.session.query(db.Tags).filter(db.Tags.id == book_id).first()
        if tagsname:
            entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                    db.Books,
                                                                    db.Books.tags.any(db.Tags.id == book_id),
                                                                    order[0],
                                                                    True, config.config_read_column)
            tagsname = tagsname.name
        else:
            abort(404)
    return render_title_template('index.html', random=random, entries=entries, pagination=pagination, id=book_id,
                                 title=_(u"Category: %(name)s", name=tagsname), page="category", order=order[1])


def render_language_books(page, name, order):
    try:
        if name.lower() != "none":
            lang_name = isoLanguages.get_language_name(get_locale(), name)
        else:
            lang_name = _("None")
    except KeyError:
        abort(404)
    if name == "none":
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db.Languages.lang_code == None,
                                                                order[0],
                                                                True, config.config_read_column,
                                                                db.books_languages_link,
                                                                db.Books.id == db.books_languages_link.c.book,
                                                                db.Languages)
    else:
        entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                                db.Books,
                                                                db.Books.languages.any(db.Languages.lang_code == name),
                                                                order[0],
                                                                True, config.config_read_column)
    return render_title_template('index.html', random=random, entries=entries, pagination=pagination, id=name,
                                 title=_(u"Language: %(name)s", name=lang_name), page="language", order=order[1])


def render_read_books(page, are_read, as_xml=False, order=None):
    sort_param = order[0] if order else []
    if not config.config_read_column:
        if are_read:
            db_filter = and_(ub.ReadBook.user_id == int(current_user.id),
                             ub.ReadBook.read_status == ub.ReadBook.STATUS_FINISHED)
        else:
            db_filter = coalesce(ub.ReadBook.read_status, 0) != ub.ReadBook.STATUS_FINISHED
    else:
        try:
            if are_read:
                db_filter = db.cc_classes[config.config_read_column].value == True
            else:
                db_filter = coalesce(db.cc_classes[config.config_read_column].value, False) != True
        except (KeyError, AttributeError, IndexError):
            log.error("Custom Column No.{} does not exist in calibre database".format(config.config_read_column))
            if not as_xml:
                flash(_("Custom Column No.%(column)d does not exist in calibre database",
                        column=config.config_read_column),
                      category="error")
                return redirect(url_for("web.index"))
            return []  # ToDo: Handle error Case for opds

    entries, random, pagination = calibre_db.fill_indexpage(page, 0,
                                                            db.Books,
                                                            db_filter,
                                                            sort_param,
                                                            True, config.config_read_column)

    if as_xml:
        return entries, pagination
    else:
        if are_read:
            name = _(u'Read Books') + ' (' + str(pagination.total_count) + ')'
            page_name = "read"
        else:
            name = _(u'Unread Books') + ' (' + str(pagination.total_count) + ')'
            page_name = "unread"
        return render_title_template('index.html', random=random, entries=entries, pagination=pagination,
                                     title=name, page=page_name, order=order[1])


def render_archived_books(page, sort_param):
    order = sort_param[0] or []
    archived_books = (ub.session.query(ub.ArchivedBook)
                      .filter(ub.ArchivedBook.user_id == int(current_user.id))
                      .filter(ub.ArchivedBook.is_archived == True)
                      .all())
    archived_book_ids = [archived_book.book_id for archived_book in archived_books]

    archived_filter = db.Books.id.in_(archived_book_ids)

    entries, random, pagination = calibre_db.fill_indexpage_with_archived_books(page, db.Books,
                                                                                0,
                                                                                archived_filter,
                                                                                order,
                                                                                True,
                                                                                True, config.config_read_column)

    name = _(u'Archived Books') + ' (' + str(pagination.total_count) + ')'
    page_name = "archived"
    return render_title_template('index.html', random=random, entries=entries, pagination=pagination,
                                 title=name, page=page_name, order=sort_param[1])


# ################################### View Books list ##################################################################


@web.route("/", defaults={'page': 1})
@web.route('/page/<int:page>')
@login_required_if_no_ano
def index(page):
    from flask import g
    if (page == 1 and not request.args and g.current_theme == 1
            and current_user.is_authenticated and not current_user.is_anonymous):
        from . import personal_home
        response = personal_home.render()
        if response is not None:
            return response
    sort_param = (request.args.get('sort') or 'stored').lower()
    return render_books_list("newest", sort_param, 1, page)


@web.route('/reading-history')
@login_required
def reading_history():
    from . import personal_home
    return personal_home.render(history=True)


@web.route('/ajax/personal-shelves', methods=['GET', 'POST'])
@login_required
def personal_shelves_api():
    from . import personal_shelves
    return personal_shelves.state()


@web.route('/my-shelves')
@login_required
def shelf_center():
    tab = request.args.get("tab")
    if tab in ("favorite", "later"):
        from . import collections_view
        return collections_view.render(tab)
    from . import shelf_center as center
    payload = dict(items=center.list_items(details=True), api=url_for("web.shelf_center_api"),
                   preview=url_for("web.shelf_preview"), create=url_for("shelf.create_shelf"))
    response = make_response(render_title_template(
        "shelf_center.html", title=_(u"My Shelves"), page="shelf_center", collection_nav="custom", payload=payload))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route('/my-shelves/creators')
@login_required
def creator_follow_center():
    from . import creator_follows
    return creator_follows.response(center=True)


@web.route('/ajax/my-shelves/creators', methods=['GET', 'POST'])
@login_required
def followed_creators():
    from . import creator_follows
    return creator_follows.response()


@web.route('/ajax/my-shelves/queue', methods=['POST'])
@login_required
def collection_queue():
    from . import collections_view
    return collections_view.update()


@web.route('/ajax/my-shelves/groups', methods=['POST'])
@login_required
def collection_groups():
    from . import shelf_groups
    return shelf_groups.handle()


@web.route('/my-shelves/editor')
@login_required
def smart_options():
    from flask import render_template
    from . import smart_filters
    if current_user.is_anonymous:
        abort(403)
    response = make_response(render_template(
        "smart_shelves.html", zh=current_user.locale in ("zh_Hant_TW", "zh_TW", "zh-Hant-TW"),
        viewer=current_user.role_viewer(), page_counts=smart_filters.has_page_counts()))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route('/ajax/my-shelves', methods=['POST'])
@login_required
def shelf_center_api():
    from . import shelf_center as center
    return center.action()


@web.route('/ajax/my-shelves/preview', methods=['POST'])
@login_required
def shelf_preview():
    from . import shelf_center as center
    return center.preview()


@web.route("/ajax/operation-tour", methods=["POST"])
@login_required
def complete_tour():
    if current_user.is_anonymous:
        abort(403)
    body = request.get_json(silent=True)
    if (not isinstance(body, dict) or set(body) != {"kind", "device"}
            or not all(isinstance(v, str) for v in body.values())):
        abort(400)
    bit = ub.TOUR_BITS.get((body["kind"], body["device"]))
    if bit is None:
        abort(400)
    table = ub.User.__table__
    ub.session.execute(table.update().where(table.c.id == current_user.id).values(
        tour_seen=table.c.tour_seen.op("|")(bit)))
    ub.session.commit()
    return jsonify(ok=True)


@web.route('/ajax/personal-home', methods=['POST'])
@login_required
def home_action():
    from . import personal_home
    return personal_home.action()


@web.route('/<data>/<sort_param>', defaults={'page': 1, 'book_id': 1})
@web.route('/<data>/<sort_param>/', defaults={'page': 1, 'book_id': 1})
@web.route('/<data>/<sort_param>/<book_id>', defaults={'page': 1})
@web.route('/<data>/<sort_param>/<book_id>/<int:page>')
@login_required_if_no_ano
def books_list(data, sort_param, book_id, page):
    prefetch = request.headers.get("X-Library-Prefetch")
    if prefetch in ("covers", "page"):
        # Reject unsupported requests before sorting, searching or rendering
        # the layout. Even a GET can persist an order or consume flash messages.
        extra_page = prefetch == "page" and (data in _STREAM_LISTS or data in ("search", "advsearch"))
        replay = request.headers.get("X-Library-Restore-Order")
        valid_order = replay in ("hotasc", "hotdesc") if data == "hot" else replay in _REPLAY_ORDERS
        if (not current_user.is_authenticated or current_user.is_anonymous
                or not valid_order
                or (data in ("read", "unread") and config.config_read_column
                    and not hasattr(db.cc_classes.get(config.config_read_column), "value"))
                or (data not in _PAGED_LIBRARY and not extra_page)):
            return "", 204, {"Cache-Control": "private, no-store"}
        g.prefetch_covers = prefetch == "covers"
        g.prefetch_page = prefetch == "page"
        # Smart shelves bypass get_sort_function and otherwise re-read their saved order.
        sort_param = request.headers["X-Library-Restore-Order"]
        response = make_response(render_books_list(data, sort_param, book_id, page))
        response.headers["Cache-Control"] = "private, no-store"
        return response
    if data == "newest":
        _book_phase("before")
    return render_books_list(data, sort_param, book_id, page)


@web.route("/table")
@login_required
def books_table():
    visibility = current_user.view_settings.get('table', {})
    cc = calibre_db.get_cc_columns(config, filter_config_custom_read=True)
    return render_title_template('book_table.html', title=_(u"Books List"), cc=cc, page="book_table",
                                 visiblility=visibility)


@web.route("/ajax/listbooks")
@login_required
def list_books():
    off = int(request.args.get("offset") or 0)
    limit = int(request.args.get("limit") or config.config_books_per_page)
    search_param = request.args.get("search")
    sort_param = request.args.get("sort", "id")
    order = request.args.get("order", "").lower()
    state = None
    join = tuple()

    if sort_param == "state":
        state = json.loads(request.args.get("state", "[]"))
    elif sort_param == "tags":
        order = [db.Tags.name.asc()] if order == "asc" else [db.Tags.name.desc()]
        join = db.books_tags_link, db.Books.id == db.books_tags_link.c.book, db.Tags
    elif sort_param == "series":
        order = [db.Series.name.asc()] if order == "asc" else [db.Series.name.desc()]
        join = db.books_series_link, db.Books.id == db.books_series_link.c.book, db.Series
    elif sort_param == "publishers":
        order = [db.Publishers.name.asc()] if order == "asc" else [db.Publishers.name.desc()]
        join = db.books_publishers_link, db.Books.id == db.books_publishers_link.c.book, db.Publishers
    elif sort_param == "authors":
        order = [db.Authors.name.asc(), db.Series.name, db.Books.series_index] if order == "asc" \
            else [db.Authors.name.desc(), db.Series.name.desc(), db.Books.series_index.desc()]
        join = db.books_authors_link, db.Books.id == db.books_authors_link.c.book, db.Authors, db.books_series_link, \
            db.Books.id == db.books_series_link.c.book, db.Series
    elif sort_param == "languages":
        order = [db.Languages.lang_code.asc()] if order == "asc" else [db.Languages.lang_code.desc()]
        join = db.books_languages_link, db.Books.id == db.books_languages_link.c.book, db.Languages
    elif order and sort_param in ["sort", "title", "authors_sort", "series_index"]:
        order = [text(sort_param + " " + order)]
    elif not state:
        order = [db.Books.timestamp.desc()]

    total_count = filtered_count = calibre_db.session.query(db.Books).filter(
        calibre_db.common_filters(allow_show_archived=True)).count()
    if state is not None:
        if search_param:
            books = calibre_db.search_query(search_param, config).all()
            filtered_count = len(books)
        else:
            query = calibre_db.generate_linked_query(config.config_read_column, db.Books)
            books = query.filter(calibre_db.common_filters(allow_show_archived=True)).all()
        entries = calibre_db.get_checkbox_sorted(books, state, off, limit, order, True)
    elif search_param:
        entries, filtered_count, __ = calibre_db.get_search_results(search_param,
                                                                    config,
                                                                    off,
                                                                    [order, ''],
                                                                    limit,
                                                                    *join)
    else:
        entries, __, __ = calibre_db.fill_indexpage_with_archived_books((int(off) / (int(limit)) + 1),
                                                                        db.Books,
                                                                        limit,
                                                                        True,
                                                                        order,
                                                                        True,
                                                                        True,
                                                                        config.config_read_column,
                                                                        *join)

    result = list()
    for entry in entries:
        val = entry[0]
        val.is_archived = entry[1] is True
        val.read_status = entry[2] == ub.ReadBook.STATUS_FINISHED
        for lang_index in range(0, len(val.languages)):
            val.languages[lang_index].language_name = isoLanguages.get_language_name(get_locale(), val.languages[
                lang_index].lang_code)
        result.append(val)

    table_entries = {'totalNotFiltered': total_count, 'total': filtered_count, "rows": result}
    js_list = json.dumps(table_entries, cls=db.AlchemyEncoder)

    response = make_response(js_list)
    response.headers["Content-Type"] = "application/json; charset=utf-8"
    return response


@web.route("/ajax/table_settings", methods=['POST'])
@login_required
def update_table_settings():
    return save_table_settings("table")


# The shared list template expects pairs of (item, count) and may switch between
# an author's display and sort names. Keep these out of the ORM identity map.
_ListItem = namedtuple("_ListItem", "id name sort")


@web.route("/author")
@login_required_if_no_ano
def author_list():
    if current_user.check_visibility(constants.SIDEBAR_AUTHOR):
        from . import creator_directory as directory
        if not request.args and directory.catalog():
            return redirect(url_for('web.creator_directory'))
        if current_user.get_view_property('author', 'dir') == 'desc':
            order = db.Authors.sort.desc()
            order_no = 0
        else:
            order = db.Authors.sort.asc()
            order_no = 1
        authors = (calibre_db.session.query(db.Authors.id, db.Authors.name, db.Authors.sort, func.count())
                   .join(db.books_authors_link).join(db.Books).filter(calibre_db.common_filters())
                   .filter(db.Authors.name != 'Unknown')
                   .group_by(db.books_authors_link.c.author).order_by(order))
        entries = [(_ListItem(author_id, name.replace('|', ','), sort_name), count)
                   for author_id, name, sort_name, count in authors]
        char_list = [(letter,) for letter in sorted({(item.sort or item.name)[:1].upper()
                                                     for item, _ in entries})]
        return render_title_template('list.html', entries=entries, folder='web.books_list', charlist=char_list,
                                     title=u"Authors", page="authorlist", data='author', order=order_no)
    else:
        abort(404)


@web.route("/downloadlist")
@login_required_if_no_ano
def download_list():
    if current_user.get_view_property('download', 'dir') == 'desc':
        order = ub.User.name.desc()
        order_no = 0
    else:
        order = ub.User.name.asc()
        order_no = 1
    if current_user.check_visibility(constants.SIDEBAR_DOWNLOAD) and current_user.role_admin():
        entries = (calibre_db.session.query(ub.User, func.count(ub.Downloads.book_id).label('count'))
                   .join(ub.Downloads).join(db.Books, db.Books.id == ub.Downloads.book_id)
                   .filter(calibre_db.common_filters()).group_by(ub.Downloads.user_id).order_by(order).all())
        char_list = ub.session.query(func.upper(func.substr(ub.User.name, 1, 1)).label('char')) \
            .filter(ub.User.role.op('&')(constants.ROLE_ANONYMOUS) != constants.ROLE_ANONYMOUS) \
            .group_by(func.upper(func.substr(ub.User.name, 1, 1))).all()
        return render_title_template('list.html', entries=entries, folder='web.books_list', charlist=char_list,
                                     title=_(u"Downloads"), page="downloadlist", data="download", order=order_no)
    else:
        abort(404)


@web.route("/publisher")
@login_required_if_no_ano
def publisher_list():
    if current_user.get_view_property('publisher', 'dir') == 'desc':
        order = db.Publishers.name.desc()
        order_no = 0
    else:
        order = db.Publishers.name.asc()
        order_no = 1
    if current_user.check_visibility(constants.SIDEBAR_PUBLISHER):
        entries = calibre_db.session.query(db.Publishers, func.count('books_publishers_link.book').label('count')) \
            .join(db.books_publishers_link).join(db.Books).filter(calibre_db.common_filters()) \
            .group_by(text('books_publishers_link.publisher')).order_by(order).all()
        no_publisher_count = (calibre_db.session.query(db.Books)
                           .outerjoin(db.books_publishers_link).outerjoin(db.Publishers)
                           .filter(db.Publishers.name == None)
                           .filter(calibre_db.common_filters())
                           .count())
        if no_publisher_count:
            entries.append([db.Category(_("None"), "-1"), no_publisher_count])
        entries = sorted(entries, key=lambda x: x[0].name.lower(), reverse=not order_no)
        char_list = generate_char_list(entries)
        return render_title_template('list.html', entries=entries, folder='web.books_list', charlist=char_list,
                                     title=_(u"Publishers"), page="publisherlist", data="publisher", order=order_no)
    else:
        abort(404)


@web.route("/series")
@login_required_if_no_ano
def series_list():
    if current_user.check_visibility(constants.SIDEBAR_SERIES):
        if current_user.get_view_property('series', 'dir') == 'desc':
            order = db.Series.sort.desc()
            order_no = 0
        else:
            order = db.Series.sort.asc()
            order_no = 1
        char_list = query_char_list(db.Series.sort, db.books_series_link)
        if current_user.get_view_property('series', 'series_view') == 'list':
            entries = calibre_db.session.query(db.Series, func.count('books_series_link.book').label('count')) \
                .join(db.books_series_link).join(db.Books).filter(calibre_db.common_filters()) \
                .group_by(text('books_series_link.series')).order_by(order).all()
            no_series_count = (calibre_db.session.query(db.Books)
                            .outerjoin(db.books_series_link).outerjoin(db.Series)
                            .filter(db.Series.name == None)
                            .filter(calibre_db.common_filters())
                            .count())
            if no_series_count:
                entries.append([db.Category(_("None"), "-1"), no_series_count])
            entries = sorted(entries, key=lambda x: x[0].name.lower(), reverse=not order_no)
            return render_title_template('list.html', entries=entries, folder='web.books_list', charlist=char_list,
                                         title=_(u"Series"), page="serieslist", data="series", order=order_no)
        else:
            entries = calibre_db.session.query(db.Books, func.count('books_series_link').label('count'),
                                               func.max(db.Books.series_index), db.Books.id) \
                .join(db.books_series_link).join(db.Series).filter(calibre_db.common_filters()) \
                .group_by(text('books_series_link.series')).order_by(order).all()
            return render_title_template('grid.html', entries=entries, folder='web.books_list', charlist=char_list,
                                         title=_(u"Series"), page="serieslist", data="series", bodyClass="grid-view",
                                         order=order_no)
    else:
        abort(404)


@web.route("/ratings")
@login_required_if_no_ano
def ratings_list():
    if current_user.check_visibility(constants.SIDEBAR_RATING):
        if current_user.get_view_property('ratings', 'dir') == 'desc':
            order = db.Ratings.rating.desc()
            order_no = 0
        else:
            order = db.Ratings.rating.asc()
            order_no = 1
        entries = calibre_db.session.query(db.Ratings, func.count('books_ratings_link.book').label('count'),
                                           (db.Ratings.rating / 2).label('name')) \
            .join(db.books_ratings_link).join(db.Books).filter(calibre_db.common_filters()) \
            .filter(db.Ratings.rating > 0) \
            .group_by(text('books_ratings_link.rating')).order_by(order).all()
        no_rating_count = (calibre_db.session.query(db.Books)
                           .outerjoin(db.books_ratings_link).outerjoin(db.Ratings)
                           .filter(or_(db.Ratings.rating == None, db.Ratings.rating == 0))
                           .filter(calibre_db.common_filters())
                           .count())
        entries.append([db.Category(_("None"), "-1", -1), no_rating_count])
        entries = sorted(entries, key=lambda x: x[0].rating, reverse=not order_no)
        return render_title_template('list.html', entries=entries, folder='web.books_list', charlist=list(),
                                     title=_(u"Ratings list"), page="ratingslist", data="ratings", order=order_no)
    else:
        abort(404)


@web.route("/formats")
@login_required_if_no_ano
def formats_list():
    if current_user.check_visibility(constants.SIDEBAR_FORMAT):
        if current_user.get_view_property('ratings', 'dir') == 'desc':
            order = db.Data.format.desc()
            order_no = 0
        else:
            order = db.Data.format.asc()
            order_no = 1
        entries = calibre_db.session.query(db.Data,
                                           func.count('data.book').label('count'),
                                           db.Data.format.label('format')) \
            .join(db.Books).filter(calibre_db.common_filters()) \
            .group_by(db.Data.format).order_by(order).all()
        no_format_count = (calibre_db.session.query(db.Books).outerjoin(db.Data)
                           .filter(db.Data.format == None)
                           .filter(calibre_db.common_filters())
                           .count())
        if no_format_count:
            entries.append([db.Category(_("None"), "-1"), no_format_count])
        return render_title_template('list.html', entries=entries, folder='web.books_list', charlist=list(),
                                     title=_(u"File formats list"), page="formatslist", data="formats", order=order_no)
    else:
        abort(404)


@web.route("/language")
@login_required_if_no_ano
def language_overview():
    if current_user.check_visibility(constants.SIDEBAR_LANGUAGE) and current_user.filter_language() == u"all":
        order_no = 0 if current_user.get_view_property('language', 'dir') == 'desc' else 1
        languages = calibre_db.speaking_language(reverse_order=not order_no, with_count=True)
        char_list = generate_char_list(languages)
        return render_title_template('list.html', entries=languages, folder='web.books_list', charlist=char_list,
                                     title=_(u"Languages"), page="langlist", data="language", order=order_no)
    else:
        abort(404)


@web.route("/category")
@login_required_if_no_ano
def category_list():
    if current_user.check_visibility(constants.SIDEBAR_CATEGORY):
        order_no = 0 if current_user.get_view_property('category', 'dir') == 'desc' else 1
        # The NULL group counts visible untagged books in the same pass.
        categories = (calibre_db.session.query(db.Tags.id, db.Tags.name, func.count())
                      .select_from(db.Books).outerjoin(db.books_tags_link).outerjoin(db.Tags)
                      .filter(calibre_db.common_filters()).group_by(db.Tags.id))
        entries = [(_ListItem(tag_id, name, None) if tag_id is not None else db.Category(_("None"), "-1"), count)
                   for tag_id, name, count in categories]
        # Preserve the former SQLite NOCASE tie order when Unicode lowercasing
        # merges distinct labels. The translated "None" was always appended last.
        nocase = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")

        def category_key(row):
            item = row[0]
            placeholder = (1 if order_no else -1) if item.id == "-1" else 0
            return item.name.lower(), placeholder, item.name.translate(nocase)

        entries.sort(key=category_key, reverse=not order_no)
        char_list = generate_char_list(entries)
        return render_title_template('list.html', entries=entries, folder='web.books_list', charlist=char_list,
                                     title=_(u"Categories"), page="catlist", data="category", order=order_no)
    else:
        abort(404)




# ################################### Download/Send ##################################################################


@web.route("/cover/<int:book_id>")
@web.route("/cover/<int:book_id>/<string:resolution>")
@login_required_if_no_ano
def get_cover(book_id, resolution=None):
    resolutions = {
        'og': constants.COVER_THUMBNAIL_ORIGINAL,
        'sm': constants.COVER_THUMBNAIL_SMALL,
        'md': constants.COVER_THUMBNAIL_MEDIUM,
        'lg': constants.COVER_THUMBNAIL_LARGE,
    }
    cover_resolution = resolutions.get(resolution, None)
    return get_book_cover(book_id, cover_resolution)


@web.route("/series_cover/<int:series_id>")
@web.route("/series_cover/<int:series_id>/<string:resolution>")
@login_required_if_no_ano
def get_series_cover(series_id, resolution=None):
    resolutions = {
        'og': constants.COVER_THUMBNAIL_ORIGINAL,
        'sm': constants.COVER_THUMBNAIL_SMALL,
        'md': constants.COVER_THUMBNAIL_MEDIUM,
        'lg': constants.COVER_THUMBNAIL_LARGE,
    }
    cover_resolution = resolutions.get(resolution, None)
    return get_series_cover_thumbnail(series_id, cover_resolution)



@web.route("/robots.txt")
def get_robots():
    try:
        return send_from_directory(constants.STATIC_DIR, "robots.txt")
    except PermissionError:
        log.error("No permission to access robots.txt file.")
        abort(403)


# PWA: Service Worker at root scope
@web.route('/sw.js')
def service_worker():
    try:
        response = send_from_directory(constants.STATIC_DIR, 'sw.js')
        # Ensure SW is always revalidated
        response.headers['Cache-Control'] = 'no-cache'
        response.headers['Content-Type'] = 'application/javascript'
        return response
    except PermissionError:
        abort(403)


@web.route("/show/<int:book_id>/<book_format>", defaults={'anyname': 'None'})
@web.route("/show/<int:book_id>/<book_format>/<anyname>")
@login_required_if_no_ano
@viewer_required
def serve_book(book_id, book_format, anyname):
    book_format = book_format.split(".")[0]
    book = calibre_db.get_book(book_id)
    data = calibre_db.get_book_format(book_id, book_format.upper())
    if not data:
        return "File not in Database"
    log.info('Serving book: %s', data.name)
    if config.config_use_google_drive:
        try:
            headers = Headers()
            headers["Content-Type"] = mimetypes.types_map.get('.' + book_format, "application/octet-stream")
            df = getFileFromEbooksFolder(book.path, data.name + "." + book_format)
            return do_gdrive_download(df, headers, (book_format.upper() == 'TXT'))
        except AttributeError as ex:
            log.error_or_exception(ex)
            return "File Not Found"
    else:
        if book_format.upper() == 'TXT':
            try:
                rawdata = open(os.path.join(config.config_calibre_dir, book.path, data.name + "." + book_format),
                               "rb").read()
                result = chardet.detect(rawdata)
                return make_response(
                    rawdata.decode(result['encoding'], 'surrogatepass').encode('utf-8', 'surrogatepass'))
            except FileNotFoundError:
                log.error("File Not Found")
                return "File Not Found"
        return send_from_directory(os.path.join(config.config_calibre_dir, book.path), data.name + "." + book_format)


@web.route("/api/sr/<int:book_id>")
@login_required_if_no_ano
def api_super_resolution(book_id):
    try:
        page = int(request.args.get('page', '0'))
        tw = int(request.args.get('tw', '0'))
        th = int(request.args.get('th', '0'))
    except ValueError:
        return make_response((b'Bad request', 400, {'Content-Type': 'text/plain'}))
    if tw <= 0 or th <= 0 or page < 0:
        return make_response((b'Bad request', 400, {'Content-Type': 'text/plain'}))

    try:
        book = calibre_db.get_book(book_id)
        if not book:
            return make_response((b'Not found', 404, {'Content-Type': 'text/plain'}))

        data = calibre_db.get_book_format(book_id, 'CBZ') or calibre_db.get_book_format(book_id, 'ZIP')
        if not data:
            return make_response((b'Not found', 404, {'Content-Type': 'text/plain'}))
        book_dir = os.path.join(config.config_calibre_dir, book.path)
        cbz_path = os.path.join(book_dir, f"{data.name}." + (data.format.lower()))
        if not os.path.isfile(cbz_path):
            return make_response((b'Not found', 404, {'Content-Type': 'text/plain'}))

        # Cache lookup
        h = hashlib.sha1(f"{book_id}:{page}:{tw}x{th}".encode('utf-8')).hexdigest()
        cache_dir = os.path.join(CACHE_DIR, 'sr', str(book_id))
        os.makedirs(cache_dir, exist_ok=True)
        cache_file = os.path.join(cache_dir, f"{h}.webp")
        if os.path.isfile(cache_file):
            return send_from_directory(cache_dir, os.path.basename(cache_file))

        # Extract page
        with zipfile.ZipFile(cbz_path, 'r') as zf:
            names = [n for n in zf.namelist() if not n.endswith('/')]
            def is_image(n):
                ln = n.lower()
                if ln.startswith('__macosx/') or ln.endswith('thumbs.db') or ln.endswith('desktop.ini'):
                    return False
                base = ln.split('/')[-1]
                if base == '.ds_store' or base.startswith('._'):
                    return False
                return any(ln.endswith(ext) for ext in ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif'))
            img_names = [n for n in names if is_image(n)]
            try:
                from natsort import natsorted
                img_names = natsorted(img_names)
            except Exception:
                img_names = sorted(img_names)
            if page >= len(img_names):
                return make_response((b'Not found', 404, {'Content-Type': 'text/plain'}))
            with zf.open(img_names[page]) as f:
                raw_bytes = f.read()
        # Try PIL
        try:
            src_img = Image.open(BytesIO(raw_bytes))
            src_img.load()
            src = src_img.convert('RGB')
        except Exception:
            # Return original bytes with guessed mimetype
            import mimetypes as _mt
            guess = _mt.guess_type(img_names[page])[0] or 'application/octet-stream'
            return make_response((raw_bytes, 200, {'Content-Type': guess, 'Cache-Control': 'no-store'}))

        target_w = max(1, tw)
        target_h = max(1, th)
        if target_w <= src.width and target_h <= src.height:
            buf0 = BytesIO()
            try:
                src.save(buf0, format='WEBP', quality=90)
                return make_response((buf0.getvalue(), 200, {'Content-Type': 'image/webp', 'Cache-Control': 'no-store'}))
            except Exception:
                buf0 = BytesIO()
                src.save(buf0, format='JPEG', quality=90)
                return make_response((buf0.getvalue(), 200, {'Content-Type': 'image/jpeg', 'Cache-Control': 'no-store'}))

        dst = src.resize((target_w, target_h), Image.LANCZOS)
        buf = BytesIO()
        mimetype = 'image/webp'
        try:
            dst.save(buf, format='WEBP', quality=90)
        except Exception:
            buf = BytesIO()
            dst.save(buf, format='JPEG', quality=90)
            mimetype = 'image/jpeg'
        data_bytes = buf.getvalue()
        # Cache best-effort
        try:
            with open(cache_file, 'wb') as wf:
                wf.write(data_bytes)
        except OSError:
            pass
        return make_response((data_bytes, 200, {'Content-Type': mimetype, 'Cache-Control': 'no-store'}))
    except Exception as e:
        # Log and return client error instead of 500
        log.error_or_exception(e)
        return make_response((b'Error', 400, {'Content-Type': 'text/plain'}))


@web.route("/download/<int:book_id>/<book_format>", defaults={'anyname': 'None'})
@web.route("/download/<int:book_id>/<book_format>/<anyname>")
@login_required_if_no_ano
@download_required
def download_link(book_id, book_format, anyname):
    client = "kobo" if "Kobo" in request.headers.get('User-Agent') else ""
    return get_download_link(book_id, book_format, client)


@web.route('/send/<int:book_id>/<book_format>/<int:convert>', methods=["POST"])
@login_required
@download_required
def send_to_ereader(book_id, book_format, convert):
    if not config.get_mail_server_configured():
        flash(_(u"Please configure the SMTP mail settings first..."), category="error")
    elif current_user.kindle_mail:
        result = send_mail(book_id, book_format, convert, current_user.kindle_mail, config.config_calibre_dir,
                           current_user.name)
        if result is None:
            flash(_(u"Book successfully queued for sending to %(kindlemail)s", kindlemail=current_user.kindle_mail),
                  category="success")
            ub.update_download(book_id, int(current_user.id))
        else:
            flash(_(u"Oops! There was an error sending this book: %(res)s", res=result), category="error")
    else:
        flash(_(u"Please update your profile with a valid Send to Kindle E-mail Address."), category="error")
    if "HTTP_REFERER" in request.environ:
        return redirect(request.environ["HTTP_REFERER"])
    else:
        return redirect(url_for('web.index'))


# ################################### Login Logout ##################################################################


@web.route('/register', methods=['GET', 'POST'])
def register():
    if not config.config_public_reg:
        abort(404)
    if current_user is not None and current_user.is_authenticated:
        return redirect(url_for('web.index'))
    if not config.get_mail_server_configured():
        flash(_(u"E-Mail server is not configured, please contact your administrator!"), category="error")
        return render_title_template('register.html', title=_("Register"), page="register")

    if request.method == "POST":
        to_save = request.form.to_dict()
        nickname = to_save.get("email", "").strip() if config.config_register_email else to_save.get('name')
        if not nickname or not to_save.get("email"):
            flash(_(u"Please fill out all fields!"), category="error")
            return render_title_template('register.html', title=_("Register"), page="register")
        try:
            nickname = check_username(nickname)
            email = check_email(to_save.get("email", ""))
        except Exception as ex:
            flash(str(ex), category="error")
            return render_title_template('register.html', title=_("Register"), page="register")

        content = ub.User()
        if check_valid_domain(email):
            content.name = nickname
            content.email = email
            password = generate_random_password()
            content.password = generate_password_hash(password)
            content.role = config.config_default_role
            content.sidebar_view = config.config_default_show
            try:
                ub.session.add(content)
                ub.session.commit()
                if feature_support['oauth']:
                    register_user_with_oauth(content)
                send_registration_mail(to_save.get("email", "").strip(), nickname, password)
            except Exception:
                ub.session.rollback()
                flash(_(u"An unknown error occurred. Please try again later."), category="error")
                return render_title_template('register.html', title=_("Register"), page="register")
        else:
            flash(_(u"Your e-mail is not allowed to register"), category="error")
            log.warning('Registering failed for user "{}" e-mail address: {}'.format(nickname,
                                                                                     to_save.get("email","")))
            return render_title_template('register.html', title=_("Register"), page="register")
        flash(_(u"Confirmation e-mail was send to your e-mail account."), category="success")
        return redirect(url_for('web.login'))

    if feature_support['oauth']:
        register_user_with_oauth()
    return render_title_template('register.html', config=config, title=_("Register"), page="register")


@web.route('/login', methods=['GET', 'POST'])
def login():
    if current_user is not None and current_user.is_authenticated:
        return redirect(url_for('web.index'))
    if config.config_login_type == constants.LOGIN_LDAP and not services.ldap:
        log.error(u"Cannot activate LDAP authentication")
        flash(_(u"Cannot activate LDAP authentication"), category="error")
    if request.method == "POST":
        form = request.form.to_dict()
        user = ub.session.query(ub.User).filter(func.lower(ub.User.name) == form['username'].strip().lower()) \
            .first()
        if config.config_login_type == constants.LOGIN_LDAP and services.ldap and user and form['password'] != "":
            login_result, error = services.ldap.bind_user(form['username'], form['password'])
            if login_result:
                login_user(user, remember=bool(form.get('remember_me')))
                ub.store_user_session()
                log.debug(u"You are now logged in as: '{}'".format(user.name))
                flash(_(u"you are now logged in as: '%(nickname)s'", nickname=user.name),
                      category="success")
                return redirect_back("web.index")
            elif login_result is None and user and check_password_hash(str(user.password), form['password']) \
                    and user.name != "Guest":
                login_user(user, remember=bool(form.get('remember_me')))
                ub.store_user_session()
                log.info("Local Fallback Login as: '{}'".format(user.name))
                flash(_(u"Fallback Login as: '%(nickname)s', LDAP Server not reachable, or user not known",
                        nickname=user.name),
                      category="warning")
                return redirect_back("web.index")
            elif login_result is None:
                log.info(error)
                flash(_(u"Could not login: %(message)s", message=error), category="error")
            else:
                ip_address = request.headers.get('X-Forwarded-For', request.remote_addr)
                log.warning('LDAP Login failed for user "%s" IP-address: %s', form['username'], ip_address)
                flash(_(u"Wrong Username or Password"), category="error")
        else:
            ip_address = request.headers.get('X-Forwarded-For', request.remote_addr)
            if form.get('forgot', "") == 'forgot':
                if user is not None and user.name != "Guest":
                    ret, __ = reset_password(user.id)
                    if ret == 1:
                        flash(_(u"New Password was send to your email address"), category="info")
                        log.info('Password reset for user "%s" IP-address: %s', form['username'], ip_address)
                    else:
                        log.error(u"An unknown error occurred. Please try again later")
                        flash(_(u"An unknown error occurred. Please try again later."), category="error")
                else:
                    flash(_(u"Please enter valid username to reset password"), category="error")
                    log.warning('Username missing for password reset IP-address: %s', ip_address)
            else:
                if user and check_password_hash(str(user.password), form['password']) and user.name != "Guest":
                    household.sign_in(user, bool(form.get('remember_me')), config)
                    if current_app.config.get('PASSKEY_ORIGIN'):
                        from .access import signed_in
                        signed_in(user, suggest=True)
                    log.debug(u"You are now logged in as: '%s'", user.name)
                    flash(_(u"You are now logged in as: '%(nickname)s'", nickname=user.name), category="success")
                    config.config_is_initial = False
                    return redirect_back("web.index")
                else:
                    log.warning('Login failed for user "{}" IP-address: {}'.format(form['username'], ip_address))
                    flash(_(u"Wrong Username or Password"), category="error")

    users = household.profiles(config)
    profiles = [u.name for u in users]
    selected = request.form.get("username", "")
    next_url = request.args.get('next', default=url_for("web.index"), type=str)
    if url_for("web.logout") == next_url:
        next_url = url_for("web.index")
    return render_title_template('login.html',
                                 household_profiles=profiles,
                                 remember_me=request.method != "POST" or bool(request.form.get("remember_me")),
                                 selected_profile=selected if selected in profiles else "",
                                 household_avatars={u.name: _avatar_url(u.id) for u in users},
                                 title=_(u"Login"),
                                 next_url=next_url,
                                 config=config,
                                 oauth_check=oauth_check,
                                 mail=config.get_mail_server_configured(), page="login")


@web.route('/logout')
@login_required
def logout():
    if current_user is not None and current_user.is_authenticated:
        household.sign_out(current_user.id)
        if feature_support['oauth'] and (config.config_login_type == 2 or config.config_login_type == 3):
            logout_oauth_user()
    log.debug(u"User logged out")
    return redirect(url_for('web.login'))


# ################################### Users own configuration #########################################################
def change_profile(kobo_support, local_oauth_check, oauth_status, translations, languages):
    to_save = request.form.to_dict()
    current_user.random_books = 0
    if current_user.role_passwd() or current_user.role_admin():
        if to_save.get("password"):
            current_user.password = generate_password_hash(to_save.get("password"))
    try:
        if to_save.get("kindle_mail", current_user.kindle_mail) != current_user.kindle_mail:
            current_user.kindle_mail = valid_email(to_save.get("kindle_mail"))
        new_email = valid_email(to_save.get("email", current_user.email))
        if not new_email:
            raise Exception(_(u"E-Mail Address can't be empty and has to be a valid E-Mail"))
        if new_email != current_user.email:
            current_user.email = check_email(new_email)
        if current_user.role_admin():
            if to_save.get("name", current_user.name) != current_user.name:
                # Query username, if not existing, change
                current_user.name = check_username(to_save.get("name"))
        current_user.random_books = 1 if to_save.get("show_random") == "on" else 0
        current_user.default_language = to_save.get("default_language", "all")
        current_user.locale = to_save.get("locale", "en")
        old_state = current_user.kobo_only_shelves_sync
        # 1 -> 0: nothing has to be done
        # 0 -> 1: all synced books have to be added to archived books, + currently synced shelfs which
        # don't have to be synced have to be removed (added to Shelf archive)
        current_user.kobo_only_shelves_sync = int(to_save.get("kobo_only_shelves_sync") == "on") or 0
        if old_state == 0 and current_user.kobo_only_shelves_sync == 1:
            kobo_sync_status.update_on_sync_shelfs(current_user.id)

    except Exception as ex:
        flash(str(ex), category="error")
        return render_title_template("user_edit.html",
                                     content=current_user,
                                     translations=translations,
                                     profile=1,
                                     languages=languages,
                                     title=_(u"%(name)s's profile", name=current_user.name),
                                     page="me",
                                     kobo_support=kobo_support,
                                     registered_oauth=local_oauth_check,
                                     oauth_status=oauth_status)

    val = 0
    for key, __ in to_save.items():
        if key.startswith('show'):
            val += int(key[5:])
    current_user.sidebar_view = val
    if to_save.get("Show_detail_random"):
        current_user.sidebar_view += constants.DETAIL_RANDOM

    try:
        ub.session.commit()
        flash(_(u"Profile updated"), category="success")
        log.debug(u"Profile updated")
    except IntegrityError:
        ub.session.rollback()
        flash(_(u"Found an existing account for this e-mail address"), category="error")
        log.debug(u"Found an existing account for this e-mail address")
    except OperationalError as e:
        ub.session.rollback()
        log.error("Database error: %s", e)
        flash(_(u"Database error: %(error)s.", error=e), category="error")


def _avatar_url(user_id):
    version = ub.session.query(ub.ProfileAvatar.version).filter_by(user_id=user_id).scalar()
    return url_for("web.avatar", version=version) if version else None


@web.app_template_global()
def profile_avatar_url():
    return _avatar_url(current_user.id) if current_user.is_authenticated else None


@web.route("/avatar/<version>.jpg")
def avatar(version):
    picture = ub.session.query(ub.ProfileAvatar).filter_by(version=version).one_or_none()
    if not picture:
        abort(404)
    if not (current_user.is_authenticated and current_user.id == picture.user_id):
        if not any(u.id == picture.user_id for u in household.profiles(config)):
            abort(404)
    return make_response(picture.jpeg, 200, {"Content-Type": "image/jpeg",
                                             "Cache-Control": "private, no-store",
                                             "X-Content-Type-Options": "nosniff"})


@web.route("/me/avatar", methods=["POST"])
@login_required
def update_avatar():
    if current_user.is_anonymous:
        abort(403)
    owner = current_user.id
    if request.form.get("reset") == "1":
        ub.session.query(ub.ProfileAvatar).filter_by(user_id=owner).delete()
    else:
        image = request.files.get("avatar")
        limit = 512 * 1024
        data = image.stream.read(limit + 1) if image else b""
        if len(data) > limit:
            return jsonify(error=_("Image too large")), 413
        try:
            # Accept only the editor's fixed-size crop. Re-encode without metadata.
            with Image.open(BytesIO(data), formats=["JPEG"]) as crop:
                if crop.size != (384, 384) or crop.format != "JPEG":
                    raise ValueError
                output = BytesIO()
                crop.convert("RGB").save(output, format="JPEG", quality=90)
        except (OSError, ValueError, Image.DecompressionBombError, SyntaxError):
            return jsonify(error=_("Invalid image")), 400
        ub.session.merge(ub.ProfileAvatar(user_id=owner, version=secrets.token_hex(16), jpeg=output.getvalue()))
    ub.session.commit()
    return jsonify(url=_avatar_url(owner))


@web.route("/me", methods=["GET", "POST"])
@login_required
def profile():
    languages = calibre_db.speaking_language()
    translations = get_available_locale()
    kobo_support = feature_support['kobo'] and config.config_kobo_sync
    if feature_support['oauth'] and config.config_login_type == 2:
        oauth_status = get_oauth_status()
        local_oauth_check = oauth_check
    else:
        oauth_status = None
        local_oauth_check = {}

    if request.method == "POST":
        change_profile(kobo_support, local_oauth_check, oauth_status, translations, languages)
    return render_title_template("user_edit.html",
                                 profile_avatar_public=any(u.id == current_user.id for u in household.profiles(config)),
                                 translations=translations,
                                 profile=1,
                                 languages=languages,
                                 content=current_user,
                                 kobo_support=kobo_support,
                                 title=_(u"%(name)s's profile", name=current_user.name),
                                 page="me",
                                 registered_oauth=local_oauth_check,
                                 oauth_status=oauth_status)


# ###################################Show single book ##################################################################


@web.route("/ajax/reader-next")
@login_required
@viewer_required
def reader_next():
    """Resolve a tab's reading order without invoking read_book or starting a read."""
    from .library_progress import _page_counts, comic_bookmark_filter

    if current_user.is_anonymous or request.args.get("account") != str(current_user.id):
        abort(403)
    raw = request.args.get("ids", "").split(",", 150)
    if len(raw) > 150 or any(not (0 < len(s) <= 18 and s.isascii() and s.isdecimal()) for s in raw):
        abort(400)
    ids = list(dict.fromkeys(map(int, raw)))
    if 0 in ids:
        abort(400)
    target = request.args.get("next", type=int)
    query = (calibre_db.session.query(db.Books)
             .filter(calibre_db.common_filters(), db.Books.id.in_(ids))
             .options(selectinload(db.Books.authors), selectinload(db.Books.languages), selectinload(db.Books.data)))
    visible = {book.id: book for book in query}
    totals = _page_counts(list(visible))
    items = []
    for key in ids:
        book = visible.get(key)
        if book is None:
            continue
        formats = check_read_formats(book)
        fmt = next((f for f in home_history.FORMATS if f in formats), None)
        if not fmt:
            continue
        warm = None
        if (key == target and fmt == "cbz" and config.config_content_thumbs_enabled
                and not config.config_use_google_drive):
            from . import reader_preferences
            count = reader_preferences.bootstrap()["settings"].get("prefetch", 5)
            # Gallery warming starts on the cover. Don't fetch it for a later bookmark.
            if count and not ub.session.query(ub.Bookmark.id).filter(
                    comic_bookmark_filter(current_user.id), ub.Bookmark.book_id == key,
                    ub.Bookmark.format == "CBZ").first():
                revision = archive_version(_comic_archive_path(book, fmt))
                if revision:
                    warm = dict(book=str(key), account=current_user.id, revision=revision,
                                count=min(count, totals.get(key, count)),
                                original=url_for("web.page_original", book_id=key, page=1))
        items.append(dict(
            id=key, title=book.title, pages=totals.get(key), warm=warm,
            author=", ".join(a.name.replace("|", ",") for a in calibre_db.order_authors([book])),
            language=", ".join(isoLanguages.get_language_name(get_locale(), lang.lang_code) for lang in book.languages),
            cover=url_for("web.get_cover", book_id=key, resolution="sm"),
            read=url_for("web.read_book", book_id=key, book_format=fmt),
            gallery=url_for("web.show_book", book_id=key)))
    response = jsonify(items=items)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/read/<int:book_id>/<book_format>")
@login_required_if_no_ano
@viewer_required
def read_book(book_id, book_format):
    book = calibre_db.get_filtered_book(book_id)

    if not book:
        flash(_(u"Oops! Selected book title is unavailable. File does not exist or is not accessible"),
              category="error")
        log.debug(u"Oops! Selected book title is unavailable. File does not exist or is not accessible")
        return redirect(url_for("web.index"))

    book.ordered_authors = calibre_db.order_authors([book], False)
    # check if book has a bookmark
    comic_base = None
    bookmark = None
    latest = None
    if current_user.is_authenticated:
        if book_format.lower() in home_history.FORMATS and not current_user.is_anonymous:
            latest = home_history.latest(int(current_user.id), book_id, book_format.lower())
            comic_base = home_history.version(latest)
        bookmark = ub.session.query(ub.Bookmark).filter(and_(ub.Bookmark.user_id == int(current_user.id),
                                                             ub.Bookmark.book_id == book_id,
                                                             ub.Bookmark.format == book_format.upper())).first()
        # A queued reread should not reopen the last spread. A newer visit wins.
        if (bookmark and comic_base and request.args.get("source") == "collection"
                and (latest.finished if latest else book_id in home_history.completed_ids(current_user.id, book_id))):
            bookmark = None


    link = '<a href="{}">{}</a>'.format(url_for('web.show_book', book_id=book.id), escape(book.title))
    read_text = N_(u"%(book)s", book=link)
    WorkerThread.add(current_user.name, TaskRead(read_text, escape(book.title)))

    if book_format.lower() == "epub":
        log.debug(u"Start epub reader for %d", book_id)
        return render_title_template('read.html', bookid=book_id, title=book.title, bookmark=bookmark)
    elif book_format.lower() == "pdf":
        log.debug(u"Start pdf reader for %d", book_id)
        return render_title_template('readpdf.html', pdffile=book_id, title=book.title)
    elif book_format.lower() == "txt":
        log.debug(u"Start txt reader for %d", book_id)
        return render_title_template('readtxt.html', txtfile=book_id, title=book.title)
    elif book_format.lower() == "djvu":
        log.debug(u"Start djvu reader for %d", book_id)
        return render_title_template('readdjvu.html', djvufile=book_id, title=book.title)
    else:
        for fileExt in constants.EXTENSIONS_AUDIO:
            if book_format.lower() == fileExt:
                entries = calibre_db.get_filtered_book(book_id)
                log.debug(u"Start mp3 listening for %d", book_id)
                return render_title_template('listenmp3.html', mp3file=book_id, audioformat=book_format.lower(),
                                             entry=entries, bookmark=bookmark)
        for fileExt in ["cbr", "cbt", "cbz"]:
            if book_format.lower() == fileExt:
                all_name = str(book_id)
                title = book.title
                if len(book.series):
                    title = title + " - " + book.series[0].name
                    if book.series_index:
                        title = title + " #" + '{0:.2f}'.format(book.series_index).rstrip('0').rstrip('.')
                log.debug(u"Start comic reader for %d", book_id)
                from . import page_favorites, reader_preferences, reading_activity
                revision = page_favorites.revision(book, fileExt)
                if "favorite" in request.args and not revision:
                    abort(404)
                favorites = dict(url=url_for("web.page_favorites_api", book_id=book_id,
                                             book_format=fileExt), revision=revision,
                                 detail=config.config_content_thumbs_enabled and
                                 _first_reader_format(book) == fileExt) if revision else None
                response = make_response(render_title_template(
                    'readcbr.html', comicfile=all_name, title=title,
                    activity_url=url_for("web.reading_activity_api", book_id=book_id, book_format=fileExt,
                                         edition=book.uuid) if comic_base and getattr(book, "uuid", None)
                    and reading_activity.preferences(current_user)["enabled"] else "",
                    comic_revision=archive_version(_comic_archive_path(book, fileExt)),
                    return_to_favorites=bool(favorites and request.args.get("source") == "favorites"),
                    page_favorites_config=favorites, reader_preferences=reader_preferences.bootstrap(),
                    reader_visit=home_history.new_visit(), comic_base=comic_base, extension=fileExt, bookmark=bookmark,
                    spread_config=_reader_spread_config(book, fileExt),
                    reader_thumbs=config.config_content_thumbs_enabled))
                response.headers["Cache-Control"] = "private, no-store"
                return response
        log.debug(u"Oops! Selected book title is unavailable. File does not exist or is not accessible")
        flash(_(u"Oops! Selected book title is unavailable. File does not exist or is not accessible"),
              category="error")
        return redirect(url_for("web.index"))


def _gallery_book(book_id):
    if current_user.is_anonymous or request.args.get("account") != str(current_user.id):
        abort(403)
    book = calibre_db.get_filtered_book(book_id)
    fmt = _first_reader_format(book) if book else None
    if fmt not in home_history.FORMATS or fmt not in check_read_formats(book):
        abort(404)
    return book, fmt


@web.route("/ajax/gallery/<int:book_id>/ai-tags", methods=["POST"])
@login_required
@viewer_required
def gallery_ai_tags(book_id):
    from . import ai_tags
    book, _fmt = _gallery_book(book_id)
    changed = ai_tags.review(book, request.get_json(silent=True))
    response = jsonify(ai_tags.gallery(book))
    response.headers["Cache-Control"] = "private, no-store"
    return response, 200 if changed else 409


@web.route("/ajax/gallery/<int:book_id>/status")
@login_required
@viewer_required
def gallery_status(book_id):
    from . import gallery_context
    response = jsonify(gallery_context.summary(*_gallery_book(book_id)))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/ajax/gallery/<int:book_id>/related")
@login_required
@viewer_required
def gallery_related(book_id):
    from . import gallery_context
    book, _fmt = _gallery_book(book_id)
    response = jsonify(gallery_context.related(book))
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _discovery_path():
    if "GALLERY_DISCOVERY_DB" in current_app.config:
        return current_app.config["GALLERY_DISCOVERY_DB"]
    from .tasks.gallery_discovery import snapshot_path
    return snapshot_path()


@web.route("/ajax/gallery/<int:book_id>/discovery")
@login_required
@viewer_required
def discovery(book_id):
    from . import gallery_context
    snapshot = _discovery_path()
    if not snapshot:
        abort(404)
    book, _fmt = _gallery_book(book_id)
    try:
        offset = int(request.args.get("offset", 0))
        limit = int(request.args.get("limit", 6))
    except ValueError:
        abort(400)
    ai = request.args.get("ai", "1")
    if offset < 0 or not 1 <= limit <= 24 or ai not in ("0", "1"):
        abort(400)
    response = jsonify(gallery_context.related(book, snapshot=snapshot, offset=offset,
                                               limit=limit, include_ai=ai == "1"))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/book/<int:book_id>/similar")
@login_required
@viewer_required
def similar_books(book_id):
    from . import gallery_context
    snapshot = _discovery_path()
    if not snapshot:
        abort(404)
    book, _fmt = _gallery_book(book_id)
    args = request.args
    filters = {key: args.get(key, "").strip() for key in ("lane", "q", "lang", "kind")}
    filters["sort"] = args.get("sort", "relevance")
    try:
        filters["page"] = int(args.get("page", "1"))
    except ValueError:
        abort(400)
    if (filters["page"] < 1 or filters["lane"] not in ("", "same", "similar", "authors")
            or filters["sort"] not in ("relevance", "title", "pages")
            or any(args.get(key, "0") not in ("0", "1") for key in ("ai", "dense"))
            or any(len(filters[key]) > limit for key, limit in (("q", 120), ("lang", 16), ("kind", 32)))):
        abort(400)
    results = gallery_context.related(book, snapshot=snapshot, filters=filters,
                                      include_ai=args.get("ai", "1") == "1")
    response = make_response(render_title_template("similar_books.html", source=book, results=results,
                                                   title=book.title, page="similar_books"))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@web.route("/book/<int:book_id>")
@login_required_if_no_ano
def show_book(book_id):
    _book_phase("before")
    entries = calibre_db.get_book_read_archived(book_id, config.config_read_column, allow_show_archived=True)
    if entries:
        _book_phase("query")
        read_book = entries[1]
        archived_book = entries[2]
        entry = entries[0]
        entry.read_status = read_book == ub.ReadBook.STATUS_FINISHED
        entry.is_archived = archived_book
        for lang_index in range(0, len(entry.languages)):
            entry.languages[lang_index].language_name = isoLanguages.get_language_name(get_locale(), entry.languages[
                lang_index].lang_code)
        cc = calibre_db.get_cc_columns(config, filter_config_custom_read=True)
        book_in_shelves = []
        shelves = ub.session.query(ub.BookShelf).filter(ub.BookShelf.book_id == book_id).all()
        for sh in shelves:
            book_in_shelves.append(sh.shelf)

        entry.tags = sort(entry.tags, key=lambda tag: tag.name)

        entry.ordered_authors = calibre_db.order_authors([entry])

        entry.email_share_list = check_send_to_ereader(entry)
        entry.reader_list = check_read_formats(entry)

        entry.audio_entries = []
        for media_format in entry.data:
            if media_format.format.lower() in constants.EXTENSIONS_AUDIO:
                entry.audio_entries.append(media_format.format.lower())

        fmt = _first_reader_format(entry)
        favorites_url = None
        if (fmt in ('cbz', 'cbr', 'cbt') and fmt in entry.reader_list and not archived_book
                and current_user.is_authenticated and not current_user.is_anonymous and current_user.role_viewer()):
            favorites_url = url_for('web.page_favorites_api', book_id=book_id, book_format=fmt)
        warm = None
        if (fmt == "cbz" and favorites_url and config.config_content_thumbs_enabled
                and not config.config_use_google_drive):
            from . import reader_preferences
            settings = reader_preferences.bootstrap()["settings"]
            warm = dict(account=current_user.id, count=settings.get("prefetch", 5))
        is_xhr = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        summary, tags = None, []
        _book_phase("meta")
        if favorites_url and not is_xhr and g.current_theme == 1 and config.config_content_thumbs_enabled:
            from . import ai_tags, gallery_context
            summary = gallery_context.summary(entry, fmt)
            _book_phase("progress")
            tags = ai_tags.gallery(entry)
            _book_phase("tags")
        result = render_title_template('detail.html',
                                     discovery_enabled=bool(summary and _discovery_path()),
                                     gallery_summary=summary, gallery_tags=tags,
                                     gallery_prefetch=warm,
                                     page_favorites_url=favorites_url,
                                     entry=entry,
                                     page_order_version=PAGE_ORDER_VERSION,
                                     comic_revision=archive_version(_comic_archive_path(entry, fmt) if fmt else None),
                                     cc=cc,
                                     is_xhr=is_xhr,
                                     title=entry.title,
                                     books_shelfs=book_in_shelves,
                                     page="book",
                                     config=config)
        _book_phase("render")
        if summary:
            result = make_response(result)
            result.headers["Cache-Control"] = "private, no-store"
        return result
    else:
        log.debug(u"Oops! Selected book title is unavailable. File does not exist or is not accessible")
        flash(_(u"Oops! Selected book title is unavailable. File does not exist or is not accessible"),
              category="error")
        return redirect(url_for("web.index"))
