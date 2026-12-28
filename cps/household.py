"""Local password sign-in and opt-in household profiles. No discovery of unlisted users."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import time

from flask import current_app, request, session
from flask_login import login_user, logout_user

from . import constants, ub


DAY = 86400
IDLE = 90 * DAY
MAX_AGE = 365 * DAY


def local_login(config):
    return (config.config_login_type == constants.LOGIN_STANDARD
            and not config.config_allow_reverse_proxy_header_login)


def profiles(config):
    if not ub.app_DB_path or not local_login(config):
        return []
    path = Path(ub.app_DB_path).with_name(".household-profiles.json")
    try:
        names = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return []
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        return []
    users = ub.session.query(ub.User).filter(ub.User.name.in_(names)).all()
    by_name = {u.name: u for u in users if not u.role_anonymous() and u.name != "Guest"}
    return [by_name[n] for n in dict.fromkeys(names) if n in by_name]


def _digest(key):
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def sign_in(user, remember, config, *, transaction=None):
    if not remember or not local_login(config):
        return login_user(user, remember=remember)
    now = int(time.time())
    key = secrets.token_urlsafe(32)
    # Only the signed Flask session holds the random per-login identifier.
    # Do not issue a second, longer-lived Flask-Login remember cookie.
    db = transaction if transaction is not None else ub.session
    db.add(ub.DeviceLogin(digest=_digest(key), user_id=user.id, created=now, last_seen=now))
    if transaction is None:
        db.commit()
    session["device_login"] = key
    session.permanent = True
    session["_remember"] = "clear"
    return login_user(user, remember=False)


def _device(user_id):
    return ub.session.query(ub.DeviceLogin).filter_by(
        digest=_digest(session["device_login"]), user_id=user_id)


def sign_out(user_id):
    if session.get("device_login"):
        _device(user_id).delete(synchronize_session=False)
        ub.session.commit()
        session.pop("device_login")
        session.pop("_permanent", None)
    else:
        ub.delete_user_session(user_id, session.get("_id", ""))
    logout_user()


def validate(user, config):
    device = _device(user.id).one_or_none() if user.is_authenticated else None
    now = int(time.time())
    if (not device or not local_login(config) or user.is_anonymous
            or now >= device.last_seen + IDLE or now >= device.created + MAX_AGE):
        sign_out(user.id)
        return
    if request.endpoint in ("static", "web.service_worker"):
        return
    # Acknowledge a network/browser change once, only after validation. Keep
    # Flask-Login's non-fresh status until the reader supplies a password.
    if not session.get("_fresh"):
        identifier = current_app.login_manager._session_identifier_generator()
        if identifier != session.get("_id"):
            session["_id"] = identifier
    # Refresh the inactivity window at most once a day.
    if now >= device.last_seen + DAY:
        _device(user.id).filter_by(last_seen=device.last_seen).update(
            {"last_seen": now}, synchronize_session=False)
        ub.session.commit()
        session.modified = True


def prune(path):
    """Use the worker's own connection, only after the daily backup."""
    source = Path(path)
    if not source.is_file():
        return
    now = int(time.time())
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='device_login'").fetchone():
            db.execute("DELETE FROM device_login WHERE last_seen <= ? OR created <= ?", (now - IDLE, now - MAX_AGE))
