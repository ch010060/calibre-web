"""Account-wide comic reader preferences. Per-book state stays separate."""
import json

from flask import abort, jsonify, request, url_for
from flask_login import current_user
from sqlalchemy import func

from . import ub


_CHOICES = {
    "hflip": (False, True),
    "vflip": (False, True),
    "rotateTimes": range(4),
    "fitMode": (66, 87, 72, 78),
    "theme": ("light", "dark"),
    "direction": (0, 1),
    "scrollbar": (0, 1),
    "arrow": (0, 1),
    "wheelflip": (0, 1),
    "autoClose": (0, 1, 2, 3),  # stay, return, end panel, next book
    "autoFullscreen": (0, 1),
    "pageDisplay": range(3),
    "descreen": (False, True),
    "resampling": ("auto", "step", "native"),
    "prefetch": range(21),
    "cacheMiB": (0, 128, 256, 512),
    "upscaleMode": ("best", "ai"),
    "dipMode": ("disabled", "autocontrast", "autolevels"),
    "profile": ("standard", "turn", "onehand"),
    "lens": (False, True),
    "dense": (False, True),
}


def _valid(key, value):
    # Checkbox booleans and radio-button integers are distinct in the reader.
    choices = _CHOICES.get(key)
    return choices is not None and type(value) is type(choices[0]) and value in choices


def _snapshot():
    saved = (current_user.view_settings or {}).get("comic_reader")
    settings = {k: v for k, v in saved.items() if _valid(k, v)} if isinstance(saved, dict) else {}
    return dict(account=current_user.id, settings=settings)


def bootstrap():
    if current_user.is_anonymous:
        return None
    return dict(_snapshot(), url=url_for("web.reader_preferences_api"))


def action():
    if current_user.is_anonymous:
        abort(403)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get("account")) is not int:
        abort(400)
    if data["account"] != current_user.id:
        # A reader can stay open after another tab switches accounts.
        abort(409)
    if data.get("action") == "save":
        patch = data.get("settings")
        if not isinstance(patch, dict) or not patch or not all(_valid(k, v) for k, v in patch.items()):
            abort(400)
        visit, sequence = data.get("visit"), data.get("sequence")
        if (type(visit) is not int or not 0 < visit < 2**53 or
                type(sequence) is not int or not 0 < sequence < 2**31):
            abort(400)
        # An unload can overtake an earlier save. Compare sequences only within
        # that reader visit, so an older open device can still make new edits.
        writer = f"v{visit}"
        saved = (current_user.view_settings or {}).get("comic_reader")
        order = saved.get("_order") if isinstance(saved, dict) else None
        stamps = {writer: sequence}
        if isinstance(order, dict) and len(order) >= 32:
            # Keep a short window of writers, not a log of every book opened.
            for key in list(order)[:-31]:
                if key != writer:
                    stamps[key] = None
        # Merge at write time so a second device can change another field
        # without replacing the rest of this account's view settings.
        views = func.coalesce(ub.User.view_settings, "{}")
        last = func.json_extract(views, f"$.comic_reader._order.{writer}")
        changes = json.dumps({"comic_reader": dict(patch, _order=stamps)})
        ub.session.query(ub.User).filter(ub.User.id == current_user.id, func.coalesce(last, 0) < sequence).update(
            {ub.User.view_settings: func.json_patch(views, changes)}, synchronize_session=False)
        ub.session.commit()
        ub.session.expire(current_user._get_current_object(), ["view_settings"])
    elif data.get("action") != "get":
        abort(400)
    response = jsonify(_snapshot())
    response.headers["Cache-Control"] = "private, no-store"
    return response
