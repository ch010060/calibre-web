"""Independent, revocable browser grants. A grant alone never opens a session."""
import ipaddress
import re
import secrets

from flask import g, request
from sqlalchemy import Column, ForeignKey, Integer, String

from . import household, ub


COOKIE = "__Host-calibre-pin"
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))


class Network(ub.Base):
    __tablename__ = "access_pin_network"
    cidr = Column(String(64), primary_key=True)


class Grant(ub.Base):
    __tablename__ = "access_pin_grant"
    __table_args__ = {"sqlite_autoincrement": True}
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id"), index=True, nullable=False)
    digest = Column(String(64), unique=True, nullable=False)
    login = Column(String(64), unique=True, nullable=False)
    created = Column(Integer, nullable=False)
    last_seen = Column(Integer, nullable=False)
    label = Column(String(60), nullable=False)
    minutes = Column(Integer, nullable=False)


class Delay(ub.Base):
    __tablename__ = "access_pin_delay"
    user_id = Column(Integer, ForeignKey("user.id"), primary_key=True)
    until = Column(Integer, nullable=False)


def networks(db):
    return [row.cidr for row in db.query(Network).order_by(Network.cidr)]


def parse_networks(values):
    if not isinstance(values, list) or len(values) > 64:
        raise ValueError
    result = set()
    for value in values:
        if not isinstance(value, str) or "/" not in value or "%" in value:
            raise ValueError
        network = ipaddress.ip_network(value)
        if not any(network.version == pool.version and network.subnet_of(pool) for pool in PRIVATE):
            raise ValueError
        result.add(str(network))
    return sorted(result)


def allowed(db):
    """Accept a single overwritten client address only from the on-host TLS proxy."""
    try:
        peer = ipaddress.ip_address(request.remote_addr or "")
        peer = getattr(peer, "ipv4_mapped", None) or peer
        headers = request.headers
        if any(k in headers for k in ("X-Scheme", "X-Forwarded-For", "X-Real-IP", "X-Forwarded-Proto",
                                      "X-Forwarded-Host", "Forwarded")):
            client = headers.get("X-Real-IP", "")
            if (not peer.is_loopback or not client or headers.get("X-Forwarded-For") != client
                    or headers.get("X-Scheme") != "https" or "%" in client):
                return False
            peer = ipaddress.ip_address(client)
        return any(peer in ipaddress.ip_network(cidr) for cidr in networks(db))
    except ValueError:
        return False


def browser(db):
    token = request.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    return db.query(Grant).filter_by(digest=household._digest(token)).one_or_none()


def active(db, now):
    grant = browser(db)
    if (not grant or grant.created + household.MAX_AGE <= now or grant.last_seen + household.IDLE <= now
            or not allowed(db)):
        return None
    return grant


def rotate(grant, login, now):
    g.pin_cookie = secrets.token_urlsafe(32)
    grant.digest = household._digest(g.pin_cookie)
    grant.login = login
    grant.last_seen = now


def enroll(db, device, now):
    previous = browser(db)
    if previous:
        db.delete(previous)
        db.flush()
        g.pin_cookie = None
    if device and allowed(db):
        grant = Grant(user_id=device.user_id, label=device.label, created=now, minutes=device.minutes)
        rotate(grant, device.digest, now)
        db.add(grant)


def cookie(response):
    if "pin_cookie" in g and response.status_code < 400:
        response.set_cookie(COOKIE, g.pin_cookie or "", max_age=household.IDLE if g.pin_cookie else 0,
                            secure=True, httponly=True, samesite="Lax", path="/")


def prune(db, now):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='access_pin_grant'").fetchone():
        db.execute("DELETE FROM access_pin_grant WHERE last_seen <= ? OR created <= ?",
                   (now - household.IDLE, now - household.MAX_AGE))
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='access_pin_delay'").fetchone():
        db.execute("DELETE FROM access_pin_delay WHERE until <= ?", (now,))
