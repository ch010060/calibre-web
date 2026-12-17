"""Optional household access controls for one configured HTTPS origin."""
from contextlib import closing
import ipaddress
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from flask_login import current_user, confirm_login
from flask_wtf.csrf import generate_csrf
from sqlalchemy import Boolean, Column, ForeignKey, Integer, String
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from . import config, household, passkeys, pin_login, ub
from .reauth_policy import needs_verification

bp = Blueprint("access", __name__, url_prefix="/access")
RECENT = 300
ATTEMPTS = 5
MINUTES = (0, 5, 15, 30, 60)


class Pin(ub.Base):
    __tablename__ = "access_pin"
    user_id = Column(Integer, ForeignKey("user.id"), primary_key=True)
    digest = Column(String(255))
    failures = Column(Integer, default=0, nullable=False)
    dismissed = Column(Boolean, default=False, nullable=False)


class Device(ub.Base):
    __tablename__ = "access_device"
    __table_args__ = {"sqlite_autoincrement": True}
    id = Column(Integer, primary_key=True)
    digest = Column(String(64), unique=True, nullable=False)
    user_id = Column(Integer, ForeignKey("user.id"), index=True, nullable=False)
    label = Column(String(60), nullable=False)
    minutes = Column(Integer, default=0, nullable=False)
    activity = Column(Integer, nullable=False)
    locked = Column(Boolean, default=False, nullable=False)
    verified = Column(Integer, default=0, nullable=False)


def configure(app, path):
    """Only an operator-selected origin can issue or consume WebAuthn requests."""
    source = Path(path).with_name(".household-origin")
    if not source.is_file():
        return
    if not callable(getattr(SecureCookieSessionInterface, "get_cookie_name", None)):
        raise RuntimeError("Configured household access requires Flask 2.0+ for isolated HTTPS cookies")
    if not passkeys.available():
        raise RuntimeError("Configured household access requires Python 3.10+ and fido2")
    origin = source.read_text(encoding="ascii").strip().lower().rstrip("/")
    parts = urlsplit(origin)
    if (not parts.hostname or "." not in parts.hostname or origin != "https://" + parts.hostname
            or not re.fullmatch(r"[a-z0-9.-]+", parts.hostname)):
        raise ValueError("Expected HTTPS domain in .household-origin")
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        app.config["PASSKEY_ORIGIN"] = origin
        return
    raise ValueError("Expected a domain, not an address in .household-origin")


def _now():
    return int(time.time())


def _enabled():
    return (request.is_secure and request.host_url.rstrip("/") == current_app.config.get("PASSKEY_ORIGIN")
            and household.local_login(config))


def _db():
    if "access_db" not in g:
        g.access_db = Session(bind=ub.session.get_bind(), expire_on_commit=False)
    return g.access_db


@bp.teardown_app_request
def _close(exc):
    db = g.pop("access_db", None)
    if db is not None:
        db.close()


def _label():
    ua = request.user_agent.string
    platform = next((title for key, title in (("iPad", "iPad"), ("iPhone", "iPhone"), ("Android", "Android"),
                                              ("Windows", "Windows"), ("Macintosh", "Mac"), ("Linux", "Linux"))
                     if key in ua), "Web")
    browser = next((title for key, title in (("Edg/", "Edge"), ("Firefox/", "Firefox"), ("Chrome/", "Chromium"),
                                             ("Safari/", "Safari")) if key in ua), None)
    return platform + (" · " + browser if browser else "")


def _pin():
    if "access_pin" not in g:
        g.access_pin = _db().query(Pin).filter_by(user_id=current_user.id).one_or_none()
    return g.access_pin


def _device():
    if not session.get("device_login"):
        return None
    if "access_device" not in g:
        digest = household._digest(session["device_login"])
        g.access_device = _db().query(Device).filter_by(user_id=current_user.id, digest=digest).one_or_none()
    return g.access_device


def _recent():
    device = _device()
    stamp = device.verified if device else session.get("pk_verified", 0)
    return (session.get("pk_uid") == current_user.id and session.get("_fresh")
            and 0 <= _now() - stamp < RECENT)


def _verified():
    device = _device()
    if device:
        device.locked = False
        device.verified = device.activity = _now()
    pin = _pin()
    if pin and pin.failures:
        pin.failures = 0
        _db().query(pin_login.Delay).filter_by(user_id=current_user.id).delete()
    _db().commit()
    session["pk_uid"] = current_user.id
    session["pk_verified"] = _now()


def signed_in(user, suggest=False):
    if not _enabled():
        return
    if session.get("device_login"):
        g.access_device = Device(user_id=user.id, digest=household._digest(session["device_login"]),
                                 label=_label(), activity=_now())
        _db().add(g.access_device)
    _verified()
    pin_login.enroll(_db(), _device() if _pin() and _pin().digest else None, _now())
    _db().commit()
    session["pk_suggest"] = bool(suggest and not (_pin() and _pin().dismissed) and not passkeys.list_keys(user.id))


def _remaining(device):
    if not device or not device.minutes or device.locked:
        return 0
    return max(0, device.activity + 60 * device.minutes - _now())


def _locked():
    device = _device()
    if device and device.minutes and not device.locked and not _remaining(device):
        changed = _db().query(Device).filter_by(id=device.id, locked=False, activity=device.activity,
                                                minutes=device.minutes).update({"locked": True, "verified": 0})
        _db().commit()
        if not changed:
            _db().refresh(device)
    return bool(device and device.locked)


def _error(code, status=400, **extra):
    return jsonify(error=code, **extra), status


def _destination(value):
    if (not isinstance(value, str) or not value.startswith("/") or value.startswith("//")
            or "\\" in value or not value.isprintable() or value.startswith(url_for("access.state"))):
        return url_for("web.index")
    return value


def _reauth():
    target = url_for("access.reauth", next=request.path if not request.is_json else url_for("web.index"))
    if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return _error("reauth_required", 403, url=target)
    return redirect(target, code=303)


@bp.before_app_request
def guard():
    """Run after household.validate and before all page, media and API handlers."""
    if request.endpoint == "static":
        return
    api = request.blueprint == "access"
    if not _enabled():
        if api:
            abort(404)
        if (current_app.config.get("PASSKEY_ORIGIN") and household.local_login(config)
                and current_user.is_authenticated and needs_verification(request, current_user)):
            return _error("https_required", 403)
        return
    if api and request.method == "POST":
        if request.headers.get("Origin") != current_app.config["PASSKEY_ORIGIN"]:
            return _error("origin", 403)
        if not request.content_length or request.content_length > 65536 or not request.is_json:
            return _error("invalid")
        g.body = request.get_json(silent=True)
        if not isinstance(g.body, dict):
            return _error("invalid")
    if not current_user.is_authenticated:
        if api and request.endpoint not in ("access.begin", "access.finish", "access.quick_login"):
            return _error("login_required", 401)
        return
    if _locked():
        if request.endpoint in ("web.logout", "access.locked", "access.status", "access.password",
                               "access.unlock", "access.begin", "access.finish"):
            return
        if not api and request.method == "GET" and (
                request.headers.get("Sec-Fetch-Dest") == "document" or request.path.startswith("/book/")
                or request.accept_mimetypes.best == "text/html"):
            return redirect(url_for("access.locked", next=request.full_path.rstrip("?")))
        return _error("locked", 423)
    if (needs_verification(request, current_user) and not _recent()
            and (request.blueprint != "admin" or current_user.role_admin())):
        return _reauth()


@bp.after_app_request
def prevent_caching(response):
    pin_login.cookie(response)
    if request.blueprint == "access" or (_enabled() and request.endpoint == "web.login"):
        response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.app_context_processor
def options():
    if not _enabled():
        return {"pk_enabled": False}
    device = _device() if current_user.is_authenticated else None
    enrolled = paused = False
    if current_user.is_authenticated:
        db = _db()
        enrolled, paused = db.query(
            db.query(passkeys.Passkey).filter_by(user_id=current_user.id).exists(),
            db.query(passkeys.PasskeyPause).filter_by(user_id=current_user.id).exists()).one()
    eligible = None
    if not current_user.is_authenticated and request.endpoint == "web.login":
        grant = pin_login.active(_db(), _now())
        if grant:
            eligible = next((u.name for u in household.profiles(config) if u.id == grant.user_id and u.is_active), None)
    return dict(pk_enabled=True, pk_base=url_for("access.state"), pk_pin_user=eligible, pk_remembered=bool(device),
                pk_can_verify=enrolled and not paused,
                pk_minutes=device.minutes if device else 0,
                pk_lockable=bool(device and _pin() and _pin().digest),
                pk_suggest=bool(current_user.is_authenticated and session.get("pk_suggest") and not enrolled
                                and not paused and not (_pin() and _pin().dismissed)))


@bp.route("")
def state():
    device = _device()
    pin = _pin()
    devices = _db().query(Device, ub.DeviceLogin).join(
        ub.DeviceLogin, Device.digest == ub.DeviceLogin.digest).filter(
        Device.user_id == current_user.id, ub.DeviceLogin.user_id == current_user.id,
        ub.DeviceLogin.last_seen > _now() - household.IDLE,
        ub.DeviceLogin.created > _now() - household.MAX_AGE).order_by(ub.DeviceLogin.created.desc())
    active = {row.digest: dict(id=row.id, label=row.label, current=row == device, last_seen=login.last_seen,
                               created=login.created) for row, login in devices}
    grants = _db().query(pin_login.Grant).filter_by(user_id=current_user.id).filter(
        pin_login.Grant.last_seen > _now() - household.IDLE, pin_login.Grant.created > _now() - household.MAX_AGE)
    for grant in grants:
        if grant.login in active:
            active[grant.login]["quick"] = True
        else:
            active[grant.login] = dict(id="grant-" + str(grant.id), label=grant.label, current=False,
                                       last_seen=grant.last_seen, created=grant.created, signed_out=True)
    return jsonify(name=current_user.name, keys=passkeys.list_keys(current_user.id), pin=bool(pin and pin.digest),
                   paused=passkeys.paused(current_user.id),
                   minutes=device.minutes if device else 0, recent=bool(_recent()), remembered=bool(device),
                   devices=list(active.values()))


@bp.route("/status")
def status():
    device = _device()
    return jsonify(user_id=current_user.id, locked=_locked(), minutes=device.minutes if device else 0, remaining=_remaining(device),
                   csrf=generate_csrf(), verified_recent=_recent(), lockable=bool(device and _pin() and _pin().digest))


@bp.route("/locked")
@bp.route("/reauth", endpoint="reauth")
def locked():
    reauth = request.endpoint == "access.reauth"
    if (_recent() if reauth else not _locked()):
        return redirect(_destination(request.args.get("next")))
    pin = _pin()
    return render_template("household_locked.html", name=current_user.name, reauth=reauth,
                           pin_blocked=not pin or not pin.digest or pin.failures >= ATTEMPTS)


@bp.route("/begin", methods=["POST"])
@bp.route("/finish", methods=["POST"], endpoint="finish")
def begin():
    purpose = g.body.get("purpose")
    user = None
    if purpose == "login":
        if current_user.is_authenticated:
            return _error("already_signed_in", 403)
        if g.body.get("username"):
            user = next((u for u in household.profiles(config) if u.name == g.body["username"]), None)
            if not user:
                return _error("invalid")
    elif purpose in ("register", "reauth", "unlock"):
        if not current_user.is_authenticated:
            return _error("login_required", 401)
        if (purpose == "unlock") != _locked():
            return _error("invalid", 403)
        if purpose == "register" and not _recent():
            return _reauth()
        user = current_user
    else:
        return _error("invalid")
    origin = current_app.config["PASSKEY_ORIGIN"]
    try:
        if request.endpoint == "access.begin":
            return jsonify(passkeys.begin(user, purpose, origin))
        label = g.body.get("label")
        if purpose == "register" and label is None:
            label = _label()
        uid = passkeys.finish(user, purpose, origin, g.body.get("credential"), label)
    except passkeys.PasskeyError:
        return _error("invalid")
    if purpose == "login":
        user = ub.session.query(ub.User).filter_by(id=uid).one_or_none()
        if not user or user.role_anonymous() or not user.is_active or user.name == "Guest":
            return _error("invalid", 403)
        household.sign_in(user, g.body.get("remember") is True, config)
        signed_in(user)
        return jsonify(ok=True, url=_destination(g.body.get("next")))
    if purpose == "register":
        session.pop("pk_suggest", None)
    else:
        confirm_login()
        _verified()
    return jsonify(ok=True)


@bp.route("/passkey-mode", methods=["POST"])
def passkey_mode():
    if not _recent():
        return _reauth()
    enabled = g.body.get("enabled")
    if type(enabled) is not bool:
        return _error("invalid")
    try:
        passkeys.set_enabled(current_user.id, enabled)
    except passkeys.PasskeyError:
        return _error("invalid")
    session.pop("pk_suggest", None)
    return jsonify(ok=True)


@bp.route("/keys", methods=["POST"])
def keys():
    if not _recent():
        return _reauth()
    key = g.body.get("id")
    if type(key) is not int or not 0 < key < 2**63:
        return _error("invalid")
    try:
        if g.body.get("action") == "remove":
            passkeys.remove(current_user.id, key)
        elif g.body.get("action") == "rename":
            passkeys.rename(current_user.id, key, g.body.get("label"))
        else:
            return _error("invalid")
    except passkeys.PasskeyError:
        return _error("invalid")
    return jsonify(ok=True)


@bp.route("/password", methods=["POST"])
def password():
    value = g.body.get("password")
    if not isinstance(value, str) or not value or not check_password_hash(current_user.password, value):
        return _error("bad_password", 403)
    confirm_login()
    _verified()
    return jsonify(ok=True)


def _settings():
    pin = _pin()
    if pin is None:
        g.access_pin = pin = Pin(user_id=current_user.id)
        _db().add(pin)
    return pin


@bp.route("/dismiss", methods=["POST"])
def dismiss():
    _settings().dismissed = True
    _db().commit()
    session.pop("pk_suggest", None)
    return jsonify(ok=True)


def _valid_pin(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9]{4}", value))


@bp.route("/pin", methods=["POST"])
def set_pin():
    if not _recent():
        return _reauth()
    value = g.body.get("pin")
    if "pin" not in g.body or (value is not None and not _valid_pin(value)):
        return _error("invalid")
    pin = _settings()
    pin.digest = generate_password_hash(value, method="pbkdf2:sha256:600000") if value else None
    pin.failures = 0
    _db().query(pin_login.Delay).filter_by(user_id=current_user.id).delete()
    _db().query(pin_login.Grant).filter_by(user_id=current_user.id).delete()
    pin_login.enroll(_db(), _device() if value else None, _now())
    if not value:
        # Existing locks still require full verification, including on other devices.
        _db().query(Device).filter_by(user_id=current_user.id).update({"minutes": 0})
    _db().commit()
    return jsonify(ok=True)


@bp.route("/minutes", methods=["POST"])
def minutes():
    device, pin = _device(), _pin()
    value = g.body.get("minutes")
    if not device or type(value) is not int or value not in MINUTES or (value and not (pin and pin.digest)):
        return _error("invalid")
    device.minutes = value
    _db().query(pin_login.Grant).filter_by(login=device.digest).update({"minutes": value})
    device.activity = _now()
    _db().commit()
    return jsonify(ok=True)


@bp.route("/activity", methods=["POST"])
def activity():
    device = _device()
    if device and device.minutes and _now() > device.activity:
        device.activity = _now()
        _db().commit()
    return jsonify(ok=True)


@bp.route("/lock", methods=["POST"])
def lock():
    device = _device()
    if not device or not (_pin() and _pin().digest):
        return _error("unavailable", 403)
    device.locked = True
    device.verified = 0
    _db().commit()
    session.pop("pk_verified", None)
    return jsonify(ok=True, url=url_for("access.locked"))


@bp.route("/pin-networks", methods=["GET", "POST"])
def pin_networks():
    if not current_user.role_admin():
        return _error("forbidden", 403)
    db = _db()
    if request.method == "POST":
        if not _recent():
            return _reauth()
        try:
            entries = pin_login.parse_networks(g.body.get("networks"))
        except ValueError:
            return _error("invalid")
        if entries != pin_login.networks(db):
            db.query(pin_login.Network).delete()
            db.add_all(pin_login.Network(cidr=item) for item in entries)
            db.commit()
    return jsonify(networks=pin_login.networks(db), recent=_recent())


def _check_pin(uid, grant=None):
    """Serialize the shared retry budget, including login, unlock and revocation."""
    value = g.body.get("pin")
    if not _valid_pin(value):
        return _error("invalid")
    db = _db()
    row = db.query(Pin).filter(Pin.user_id == uid, Pin.digest.isnot(None), Pin.failures < ATTEMPTS)
    if not row.update({"failures": Pin.failures + 1}, synchronize_session=False):
        db.rollback()
        return _error("pin_blocked", 403)
    now = _now()
    # Recheck under SQLite's write lock before consuming a try or granting a session.
    if grant and not pin_login.active(db, now):
        db.rollback()
        return _error("unavailable", 403)
    delay = db.query(pin_login.Delay).filter_by(user_id=uid).one_or_none()
    if delay and delay.until > now:
        remaining = delay.until - now
        db.rollback()
        return _error("wait", 429, retry_after=remaining)
    pin = db.query(Pin).populate_existing().filter_by(user_id=uid).one()
    if not check_password_hash(pin.digest, value):
        wait = {3: 5, 4: 30}.get(pin.failures, 0)
        if wait:
            db.merge(pin_login.Delay(user_id=uid, until=now + wait))
        db.commit()
        return _error("pin_blocked" if pin.failures >= ATTEMPTS else "bad_pin", 403, retry_after=wait)
    pin.failures = 0
    if delay:
        db.delete(delay)
    return None


@bp.route("/pin-login", methods=["POST"])
def quick_login():
    if current_user.is_authenticated:
        return _error("already_signed_in", 403)
    db = _db()
    grant = pin_login.active(db, _now())
    if not grant:
        return _error("unavailable", 403)
    user = next((u for u in household.profiles(config)
                 if u.id == grant.user_id and u.name == g.body.get("username") and u.is_active), None)
    if not user:
        return _error("unavailable", 403)
    error = _check_pin(user.id, grant)
    if error:
        return error
    session.clear()
    household.sign_in(user, True, config, transaction=db)
    session["_fresh"] = False
    digest = household._digest(session["device_login"])
    now = _now()
    db.add(Device(user_id=user.id, digest=digest, label=_label(), activity=now, minutes=grant.minutes))
    pin_login.rotate(grant, digest, now)
    db.commit()
    return jsonify(ok=True, url=_destination(g.body.get("next")))


@bp.route("/unlock", methods=["POST"])
def unlock():
    device = _device()
    if not device or not _locked():
        return _error("unavailable", 403)
    error = _check_pin(current_user.id)
    if error:
        return error
    device.locked = False
    device.verified = 0
    device.activity = _now()
    _db().commit()
    session.pop("pk_verified", None)
    return jsonify(ok=True)


@bp.route("/forget", methods=["POST"])
def forget():
    db = _db()
    grant = pin_login.browser(db)
    if grant and grant.user_id == current_user.id:
        db.delete(grant)
    db.commit()
    g.pin_cookie = None
    household.sign_out(current_user.id)
    return jsonify(ok=True, url=url_for("web.login"))


@bp.route("/devices", methods=["POST"])
def devices():
    if not _recent():
        return _reauth()
    key = g.body.get("id")
    device = _device()
    db = _db()
    entries = db.query(Device).filter_by(user_id=current_user.id)
    logins = db.query(ub.DeviceLogin).filter_by(user_id=current_user.id)
    grants = db.query(pin_login.Grant).filter_by(user_id=current_user.id)
    if key == "others":
        if device:
            entries = entries.filter(Device.id != device.id)
            logins = logins.filter(ub.DeviceLogin.digest != device.digest)
            grants = grants.filter(pin_login.Grant.login != device.digest)
    else:
        if type(key) is int and 0 < key < 2**63:
            entry = entries.filter_by(id=key).one_or_none()
            digest = entry.digest if entry else None
        elif isinstance(key, str) and re.fullmatch("grant-[0-9]{1,18}", key):
            grant = grants.filter_by(id=int(key[6:])).one_or_none()
            digest = grant.login if grant else None
        else:
            return _error("invalid")
        if not digest or (device and digest == device.digest):
            return _error("invalid")
        entries = entries.filter_by(digest=digest)
        logins = logins.filter_by(digest=digest)
        grants = grants.filter_by(login=digest)
    grants.delete(synchronize_session=False)
    entries.delete(synchronize_session=False)
    logins.delete(synchronize_session=False)
    db.commit()
    return jsonify(ok=True)


def prune(path):
    source = Path(path)
    if not source.is_file():
        return
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        pin_login.prune(db, _now())
        if db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN "
                      "('access_device', 'device_login')").fetchone()[0] == 2:
            db.execute("DELETE FROM access_device WHERE NOT EXISTS (SELECT 1 FROM device_login "
                       "WHERE device_login.digest=access_device.digest AND device_login.user_id=access_device.user_id)")
