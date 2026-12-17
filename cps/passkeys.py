"""WebAuthn ceremonies for local accounts, scoped to a configured HTTPS origin."""
from contextlib import closing
from hashlib import sha256
import logging
from pathlib import Path
import secrets
import sqlite3
from struct import error as StructError
import sys
import time
from urllib.parse import urlsplit

from flask import session
from sqlalchemy import Boolean, Column, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import ub


LIFETIME = 120
_TOKEN = "passkey_ceremony"
# Fido2Server otherwise emits persistent credential identifiers at INFO.
logging.getLogger("fido2.server").setLevel(logging.WARNING)


class PasskeyError(ValueError):
    """The caller should offer a new ceremony or the password form."""


def available():
    """Only sites configured to use passkeys require the WebAuthn runtime."""
    if sys.version_info < (3, 10):
        return False
    try:
        from fido2 import server, webauthn
        return bool(server.Fido2Server and webauthn.RegistrationResponse and webauthn.AuthenticationResponse)
    except (ImportError, AttributeError):
        return False


class Passkey(ub.Base):
    __tablename__ = "passkey"
    __table_args__ = {"sqlite_autoincrement": True}
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    handle = Column(LargeBinary, nullable=False)
    credential_id = Column(LargeBinary, unique=True, nullable=False)
    public_data = Column(LargeBinary, nullable=False)
    counter = Column(Integer, nullable=False)
    backup_eligible = Column(Boolean, nullable=False)
    label = Column(String(64), nullable=False)
    created = Column(Integer, nullable=False)
    last_used = Column(Integer)


class PasskeyPause(ub.Base):
    """Absence preserves the behavior of existing credentials after upgrade."""
    __tablename__ = "passkey_pause"
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)


class PasskeyChallenge(ub.Base):
    __tablename__ = "passkey_challenge"
    digest = Column(LargeBinary, primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), index=True)
    purpose = Column(String(16), nullable=False)
    origin = Column(String(255), nullable=False)
    challenge = Column(String(128), nullable=False)
    handle = Column(LargeBinary)
    expires = Column(Integer, nullable=False, index=True)


def _server(origin):
    from fido2.server import Fido2Server
    from fido2.webauthn import PublicKeyCredentialRpEntity

    rp = urlsplit(origin)
    if rp.scheme != "https" or not rp.hostname or rp.username is not None or origin != "https://" + rp.netloc:
        raise PasskeyError()
    server = Fido2Server(PublicKeyCredentialRpEntity(id=rp.hostname, name="Calibre-Web"),
                         verify_origin=lambda actual: actual == origin)
    server.timeout = LIFETIME * 1000
    return server


def _session():
    # Consume challenges in a dedicated transaction, independent of any other request's ORM state.
    return Session(bind=ub.session.get_bind())


def _digest(token):
    return sha256(token.encode("ascii")).digest()


def paused(user_id):
    with closing(_session()) as db:
        return db.query(PasskeyPause).filter_by(user_id=user_id).first() is not None


def set_enabled(user_id, enabled):
    with closing(_session()) as db:
        # Serialize with key removal and invalidate any outstanding named ceremony.
        db.query(PasskeyChallenge).filter_by(user_id=user_id).delete(synchronize_session=False)
        if not db.query(Passkey.id).filter_by(user_id=user_id).first():
            raise PasskeyError()
        pause = db.query(PasskeyPause).filter_by(user_id=user_id)
        if enabled:
            pause.delete(synchronize_session=False)
        elif not pause.first():
            db.add(PasskeyPause(user_id=user_id))
        db.commit()


def begin(user, purpose, origin):
    """Return JSON-ready publicKey options. A null user requests discoverable login."""
    from fido2.webauthn import (AttestedCredentialData, AuthenticatorAttachment, PublicKeyCredentialUserEntity,
                                ResidentKeyRequirement, UserVerificationRequirement)

    if purpose not in ("register", "login", "unlock", "reauth") or (user is None and purpose != "login"):
        raise PasskeyError()
    server = _server(origin)
    uid = user.id if user is not None else None
    now = int(time.time())
    with closing(_session()) as db:
        if uid is not None and db.query(PasskeyPause).filter_by(user_id=uid).first():
            raise PasskeyError()
        keys = db.query(Passkey).filter_by(user_id=uid).order_by(Passkey.id).all() if uid is not None else []
        creds = [AttestedCredentialData(key.public_data) for key in keys]
        handle = None
        if purpose == "register":
            handle = keys[0].handle if keys else secrets.token_bytes(32)
            options, state = server.register_begin(
                PublicKeyCredentialUserEntity(id=handle, name=user.name, display_name=user.name),
                credentials=creds, resident_key_requirement=ResidentKeyRequirement.REQUIRED,
                authenticator_attachment=AuthenticatorAttachment.PLATFORM,
                user_verification=UserVerificationRequirement.REQUIRED)
        else:
            options, state = server.authenticate_begin(
                credentials=creds or None, user_verification=UserVerificationRequirement.REQUIRED)
        previous = session.get(_TOKEN)
        if previous:
            db.query(PasskeyChallenge).filter_by(digest=_digest(previous)).delete(synchronize_session=False)
        token = secrets.token_urlsafe(32)
        db.add(PasskeyChallenge(digest=_digest(token), purpose=purpose, origin=origin, user_id=uid,
                                challenge=state["challenge"], handle=handle, expires=now + LIFETIME))
        db.commit()
    session[_TOKEN] = token
    return dict(options.public_key)


def _consume(db, user, purpose, origin):
    token = session.pop(_TOKEN, None)
    if not token:
        raise PasskeyError()
    query = db.query(PasskeyChallenge).filter_by(digest=_digest(token))
    pending = query.one_or_none()
    if pending is None:
        raise PasskeyError()
    db.expunge(pending)
    # Two workers may have read this challenge. Only one can delete and consume it.
    if query.delete(synchronize_session=False) != 1:
        raise PasskeyError()
    db.commit()
    if (pending.purpose != purpose or pending.origin != origin or pending.expires <= int(time.time())
            or pending.user_id != (user.id if user is not None else None)):
        raise PasskeyError()
    return pending


def _label(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 64 or not value.strip().isprintable():
        raise PasskeyError()
    return value.strip()


def _parse(credential, registration):
    from fido2.webauthn import AuthenticationResponse, RegistrationResponse

    if not isinstance(credential, dict) or credential.get("type") != "public-key":
        raise PasskeyError()
    # Older clients can omit attachment. Phone-assisted sign-in is still allowed.
    if registration and credential.get("authenticatorAttachment") not in (None, "platform"):
        raise PasskeyError()
    try:
        response = (RegistrationResponse if registration else AuthenticationResponse).from_dict(credential)
        if response.response.client_data.cross_origin is not False or not 1 <= len(response.raw_id) <= 1023:
            raise PasskeyError()
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError,
            RecursionError, StructError) as exc:
        raise PasskeyError() from exc
    return response


def finish(user, purpose, origin, credential, label=""):
    """Validate and return the owning user ID. The caller enforces local-account eligibility."""
    from fido2.webauthn import UserVerificationRequirement

    with closing(_session()) as db:
        pending = _consume(db, user, purpose, origin)
        server = _server(origin)
        state = {"challenge": pending.challenge, "user_verification": UserVerificationRequirement.REQUIRED}
        response = _parse(credential, purpose == "register")
        now = int(time.time())
        try:
            if purpose == "register":
                data = server.register_complete(state, response)
                public = data.credential_data
                if (not public or public.credential_id != response.raw_id
                        or public.public_key.get(3) not in {p.alg for p in server.allowed_algorithms}
                        or (data.is_backed_up() and not data.is_backup_eligible())):
                    raise PasskeyError()
                uid = pending.user_id
                db.add(Passkey(user_id=uid, handle=pending.handle, credential_id=response.raw_id,
                               public_data=bytes(public), counter=data.counter, backup_eligible=data.is_backup_eligible(),
                               label=_label("Passkey" if label in (None, "") else label), created=now))
                db.flush()
                if db.query(PasskeyPause).filter_by(user_id=uid).first():
                    raise PasskeyError()
            else:
                uid = _verify(db, server, state, pending.user_id, response, now)
            db.commit()
        except (ValueError, TypeError, KeyError, AssertionError, IntegrityError) as exc:
            raise PasskeyError() from exc
    return uid


def _verify(db, server, state, expected_user_id, response, now):
    from fido2.webauthn import AttestedCredentialData

    key = db.query(Passkey).filter_by(credential_id=response.raw_id).one_or_none()
    handle = response.response.user_handle
    if (not key or (expected_user_id is not None and expected_user_id != key.user_id)
            or (expected_user_id is None and handle is None) or (handle is not None and handle != key.handle)):
        raise PasskeyError()
    server.authenticate_complete(state, [AttestedCredentialData(key.public_data)], response)
    data = response.response.authenticator_data
    # Synced authenticators may always report zero. A nonzero counter must advance.
    if (data.is_backup_eligible() != key.backup_eligible or (data.is_backed_up() and not key.backup_eligible)
            or ((data.counter or key.counter) and data.counter <= key.counter)):
        raise PasskeyError()
    row = db.query(Passkey).filter_by(id=key.id, counter=key.counter, credential_id=key.credential_id)
    # A discoverable login only identifies its owner here. Check atomically
    # with the successful assertion, including when a synced counter is zero.
    blocked = db.query(PasskeyPause).filter_by(user_id=key.user_id).exists()
    if row.filter(~blocked).update({"counter": data.counter, "last_used": now}, synchronize_session=False) != 1:
        raise PasskeyError()
    return key.user_id


def list_keys(user_id):
    with closing(_session()) as db:
        return [dict(id=key.id, label=key.label, created=key.created, last_used=key.last_used)
                for key in db.query(Passkey).filter_by(user_id=user_id).order_by(Passkey.id)]


def rename(user_id, key_id, label):
    with closing(_session()) as db:
        row = db.query(Passkey).filter_by(user_id=user_id, id=key_id)
        if row.update({"label": _label(label)}, synchronize_session=False) != 1:
            raise PasskeyError()
        db.commit()


def remove(user_id, key_id):
    with closing(_session()) as db:
        row = db.query(Passkey).filter_by(user_id=user_id, id=key_id)
        if row.delete(synchronize_session=False) != 1:
            raise PasskeyError()
        if not db.query(Passkey.id).filter_by(user_id=user_id).first():
            db.query(PasskeyPause).filter_by(user_id=user_id).delete(synchronize_session=False)
        db.commit()


def prune(path):
    """Called by the daily worker, including on pre-passkey databases."""
    source = Path(path)
    if not source.is_file():
        return
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='passkey_challenge'").fetchone():
            db.execute("DELETE FROM passkey_challenge WHERE expires <= ?", (int(time.time()),))
