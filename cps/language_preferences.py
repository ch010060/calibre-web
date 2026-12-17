"""Per-account language display settings, independent of library filters."""
import json

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import Integer, func

from . import calibre_db, db, ub
from .language_badges import LANGUAGE_ALIASES, enabled_languages


language_preferences = Blueprint("language_preferences", __name__)


def _counts():
    # Count each book once per language even with duplicate aliases. Only
    # books with no language at all belong to the unset group.
    code = func.lower(func.trim(db.Languages.lang_code))
    books = (calibre_db.session.query(
        func.max(code.in_(LANGUAGE_ALIASES["zh"]).cast(Integer)).label("zh"),
        func.max(code.in_(LANGUAGE_ALIASES["ja"]).cast(Integer)).label("ja"),
        func.count(func.nullif(code, "")).label("assigned"))
        .select_from(db.Books).outerjoin(db.books_languages_link).outerjoin(db.Languages)
        .filter(calibre_db.common_filters()).group_by(db.Books.id).subquery())
    zh, ja, unset = calibre_db.session.query(
        func.sum(books.c.zh), func.sum(books.c.ja), func.sum((books.c.assigned == 0).cast(Integer))).one()
    return dict(zh=int(zh or 0), ja=int(ja or 0), unset=int(unset or 0))


@language_preferences.route("/ajax/language-badges", methods=["GET", "POST"])
@login_required
def preferences():
    if current_user.is_anonymous:
        abort(403)
    if request.method == "POST":
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or type(data.get("account")) is not int:
            abort(400)
        if data["account"] != current_user.id:
            abort(409)
        values = data.get("enabled")
        if (not isinstance(values, list) or len(values) > len(LANGUAGE_ALIASES)
                or not all(isinstance(key, str) and key in LANGUAGE_ALIASES for key in values)
                or len(set(values)) != len(values)):
            abort(400)
        # Merge in SQLite to preserve other preferences saved on another device.
        table = ub.User.__table__
        views = func.coalesce(func.nullif(table.c.view_settings, "null"), "{}")
        ub.session.execute(table.update().where(table.c.id == current_user.id).values(
            view_settings=func.json_set(views, "$.language_badges", func.json(json.dumps(values)))))
        ub.session.commit()
        ub.session.expire(current_user._get_current_object(), ["view_settings"])

    response = jsonify(account=current_user.id, enabled=enabled_languages(current_user),
                       counts=_counts() if request.method != "POST" else None)
    response.headers["Cache-Control"] = "private, no-store"
    return response
