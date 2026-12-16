"""Manage only synonyms previously written and verified for this library/index."""
import hashlib
import json
import sqlite3
import uuid
from typing import NamedTuple

from . import config, library_history, search_meilisearch as meili
from .database_maintenance import MaintenanceError
from .search_aliases import active_synonyms, normalize


class AliasPlan(NamedTuple):
    before: dict
    after: dict
    previous: dict
    managed: dict
    pending: dict
    recovered: dict

    @property
    def changed(self):
        return sum(self.before.get(k) != self.after.get(k) for k in self.before.keys() | self.after.keys())


def _canonical(mapping):
    if not isinstance(mapping, dict):
        raise MaintenanceError("verify")
    result = {}
    for key, values in mapping.items():
        if (not isinstance(key, str) or not isinstance(values, list)
                or not all(isinstance(value, str) for value in values)):
            raise MaintenanceError("verify")
        result[key] = sorted(set(values))
    return result


def _state(db, library, target):
    if not db:
        return {}, None
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    owned = pending = None
    if "managed_synonyms" in tables:
        owned = db.execute("SELECT library, rules FROM managed_synonyms WHERE target=?", (target,)).fetchone()
    if "alias_updates" in tables:
        pending = db.execute("SELECT library, intent FROM alias_updates WHERE target=?", (target,)).fetchone()
    if any(row and row[0] != library for row in (owned, pending)):
        raise MaintenanceError("ownership")
    return (_canonical(json.loads(owned[1])) if owned else {},
            json.loads(pending[1]) if pending and pending[1] else None)


def _save(app, library, target, previous, pending, managed, intent):
    # Compare and swap the journal and ownership in one local transaction.
    with library_history.history(app, write=True) as db:
        db.execute("BEGIN IMMEDIATE")
        if _state(db, library, target) != (previous, pending):
            raise MaintenanceError("changed")
        if previous != managed:
            db.execute("CREATE TABLE IF NOT EXISTS managed_synonyms "
                       "(target TEXT PRIMARY KEY, library TEXT NOT NULL, rules TEXT NOT NULL)")
            db.execute("INSERT INTO managed_synonyms VALUES (?, ?, ?) ON CONFLICT(target) "
                       "DO UPDATE SET rules=excluded.rules", (target, library, json.dumps(managed, sort_keys=True)))
        if pending != intent:
            db.execute("CREATE TABLE IF NOT EXISTS alias_updates "
                       "(target TEXT PRIMARY KEY, library TEXT NOT NULL, intent TEXT)")
            db.execute("INSERT INTO alias_updates VALUES (?, ?, ?) ON CONFLICT(target) "
                       "DO UPDATE SET intent=excluded.intent", (target, library, json.dumps(intent) if intent else None))


def _digest(rules):
    return hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()


def _latest(client):
    rows = client.request("GET", "/tasks", params={
        "indexUids": client.uid, "types": "settingsUpdate", "limit": 1})["results"]
    return rows[0] if rows else {}


def _recover(client, previous, pending):
    if not pending:
        return previous
    uid = pending["uid"]
    if uid is None:
        # Lost response or local failure between HTTP acceptance and saving the UID.
        task = _latest(client)
        if task.get("uid", -1) <= pending["watermark"]:
            return previous
    else:
        task = client.request("GET", "/tasks/" + str(uid))
    if (task.get("indexUid") != client.uid or task.get("type") != "settingsUpdate"
            or (uid is not None and uid != task.get("uid"))):
        raise MaintenanceError("alias_verify")
    if task.get("status") in ("canceled", "failed"):
        return previous
    if task.get("status") != "succeeded":
        raise MaintenanceError("alias_pending")
    if uid is None:
        sent = task.get("details", {}).get("synonyms")
        if sent is None or _digest(_canonical(sent)) != pending["digest"]:
            # No proof this was our update. Preserve the unrecognized keys.
            return previous
    return pending["managed"]


def preview(client, identity, app, library, docs):
    desired = _canonical(active_synonyms(tag for doc in docs.values() for tag in doc["tags"]))
    with library_history.history(app) as db:
        previous, pending = _state(db, library, identity[0]) if identity else ({}, None)
    recovered = _recover(client, previous, pending)
    before = {}
    if identity and (desired or previous or pending):
        before = _canonical(client.request("GET", client.prefix + "/settings/synonyms"))
        if client.identity() != identity:
            raise MaintenanceError("changed")
    # A colliding manual key always wins, even if its values are indistinguishable
    # from a generated rule. Relinquish an entire key after any manual target edit.
    after = {k: v for k, v in before.items() if recovered.get(k) != v}
    protected = {normalize(key) for key in after}
    managed = {k: v for k, v in desired.items() if normalize(k) not in protected}
    after.update(managed)
    return AliasPlan(before, after, previous, managed, pending, recovered)


def _preflight(client):
    # Only contact the configured local service. Never follow URLs from index settings.
    embedders = client.request("GET", client.prefix + "/settings/embedders")
    ollama = [entry for entry in embedders.values() if entry.get("source") == "ollama"]
    if not ollama:
        return
    url = getattr(config, "ai_embeddings_url", "")
    model = getattr(config, "ai_embeddings_model", "")
    if not url or not model or any(entry.get("model") != model or entry.get("url") not in
                                   (url, meili._normalize_meili_embedder_url(url)) for entry in ollama):
        raise MaintenanceError("alias_offline")
    if not meili._embed("Calibre-Web", allow_model_load=True):
        raise MaintenanceError("alias_offline")


def _counts(client):
    stats = client.request("GET", client.prefix + "/stats")
    if stats.get("isIndexing"):
        raise MaintenanceError("busy")
    return stats["numberOfDocuments"], stats.get("numberOfEmbeddedDocuments")


def _finish(app, library, target, previous, intent, managed):
    _save(app, library, target, previous, intent, managed, None)


def apply(client, identity, app, library, plan, guard):
    """Recover the previous write before changing any more settings."""
    try:
        return _apply(client, identity, app, library, plan, guard)
    except sqlite3.Error as exc:
        raise MaintenanceError("alias_pending") from exc


def _apply(client, identity, app, library, plan, guard):
    if not plan.before and not plan.after and not plan.previous and not plan.pending:
        return 0
    route = client.prefix + "/settings/synonyms"
    target = identity[0]
    if plan.changed:
        _preflight(client)
        baseline = _counts(client)
        watermark = _latest(client).get("uid", -1)
    live = client.request("GET", route)
    if _canonical(live) != plan.before:
        raise MaintenanceError("changed")
    guard()
    if client.identity() != identity:
        raise MaintenanceError("changed")
    if not plan.changed:
        if plan.pending or plan.previous != plan.managed:
            _finish(app, library, target, plan.previous, plan.pending, plan.managed)
        return 0

    # Save only managed rules and a fingerprint of the payload, never copy
    # manual settings into the journal. Keep the original manual value order.
    body = {k: live[k] if k not in plan.managed else v for k, v in plan.after.items()}
    intent = dict(token=uuid.uuid4().hex, uid=None, managed=plan.managed,
                  watermark=watermark, digest=_digest(plan.after))
    _save(app, library, target, plan.previous, plan.pending, plan.recovered, intent)

    def submitted(uid):
        nonlocal intent
        acknowledged = dict(intent, uid=uid)
        _save(app, library, target, plan.recovered, intent, plan.recovered, acknowledged)
        intent = acknowledged

    try:
        client.write("PUT", route, body, submitted=submitted)
    except MaintenanceError as exc:
        if str(exc) == "timeout":
            raise MaintenanceError("alias_pending") from exc
        raise
    if _canonical(client.request("GET", route)) != plan.after or _counts(client) != baseline:
        raise MaintenanceError("alias_verify")
    latest = client.identity()
    if not latest or latest[0] != target:
        raise MaintenanceError("changed")
    guard()
    _finish(app, library, target, plan.recovered, intent, plan.managed)
    return plan.changed
