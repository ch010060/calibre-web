"""Manage only synonyms previously written and verified for this library/index."""
import json
from typing import NamedTuple

from . import library_history
from .database_maintenance import MaintenanceError
from .search_aliases import active_synonyms, normalize


class AliasPlan(NamedTuple):
    before: dict
    after: dict
    previous: dict
    managed: dict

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


def _previous(app, library, target):
    with library_history.history(app) as db:
        if db and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='managed_synonyms'").fetchone():
            row = db.execute("SELECT library, rules FROM managed_synonyms WHERE target=?", (target,)).fetchone()
            if row:
                if row[0] != library:
                    raise MaintenanceError("ownership")
                return _canonical(json.loads(row[1]))
    return {}


def preview(client, identity, app, library, docs):
    desired = _canonical(active_synonyms(tag for doc in docs.values() for tag in doc["tags"]))
    previous = _previous(app, library, identity[0]) if identity else {}
    before = {}
    if identity and (desired or previous):
        before = _canonical(client.request("GET", client.prefix + "/settings/synonyms"))
        if client.identity() != identity:
            raise MaintenanceError("changed")
    # A colliding manual key always wins, even if its values are indistinguishable
    # from a generated rule. Relinquish an entire key after any manual target edit.
    after = {k: v for k, v in before.items() if previous.get(k) != v}
    protected = {normalize(key) for key in after}
    managed = {k: v for k, v in desired.items() if normalize(k) not in protected}
    after.update(managed)
    return AliasPlan(before, after, previous, managed)


def apply(client, identity, app, library, plan, guard):
    """PUT replaces the whole map. Check for drift even after a document upload."""
    changed = plan.changed
    if not plan.before and not plan.after and not plan.previous:
        return 0
    route = client.prefix + "/settings/synonyms"
    live = client.request("GET", route)
    if _canonical(live) != plan.before or _previous(app, library, identity[0]) != plan.previous:
        raise MaintenanceError("changed")
    guard()
    if client.identity() != identity:
        raise MaintenanceError("changed")
    if changed:
        # Preserve manual entries verbatim, including their original value order.
        body = {k: live[k] if k not in plan.managed else v for k, v in plan.after.items()}
        client.write("PUT", route, body)
        if _canonical(client.request("GET", route)) != plan.after:
            raise MaintenanceError("verify")
        latest = client.identity()
        if not latest or latest[0] != identity[0]:
            raise MaintenanceError("changed")
    if plan.previous != plan.managed:
        with library_history.history(app, write=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS managed_synonyms "
                       "(target TEXT PRIMARY KEY, library TEXT NOT NULL, rules TEXT NOT NULL)")
            saved = db.execute(
                "INSERT INTO managed_synonyms VALUES (?, ?, ?) ON CONFLICT(target) "
                "DO UPDATE SET rules=excluded.rules WHERE managed_synonyms.library=excluded.library "
                "AND managed_synonyms.rules=?",
                (identity[0], library, json.dumps(plan.managed, sort_keys=True),
                 json.dumps(plan.previous, sort_keys=True)))
            if saved.rowcount != 1:
                raise MaintenanceError("changed")
    guard()
    return changed
