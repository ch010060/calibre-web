"""Reconcile the complete local catalog with a single dedicated Meilisearch index."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import time

from . import config, library_history, search_meilisearch as meili, ub
from .database_maintenance import MaintenanceError, _catalog_stamp, _connect, _identity
from .task_progress import report

_CHUNK = 500
_SETTINGS = {
    "searchableAttributes": ["title", "tags", "series", "authors", "publisher", "comments"],
    "filterableAttributes": ["tags", "authors", "series"],
}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _document_digest(doc):
    # Legacy ORM relationships had no author ordering. Compare the same names
    # including multiplicity without rearranging the actual uploaded document.
    authors = doc.get("authors")
    if isinstance(authors, list) and all(isinstance(name, str) for name in authors):
        doc = dict(doc, authors=sorted(authors))
    return _digest(doc)


def _documents(db, schema):
    """Single snapshot, no visibility filters or per-book ORM queries."""
    docs = {
        key: dict(id=key, title=title, authors=[], tags=[], publisher=[], series=[], comments="")
        for key, title in db.execute(f"SELECT id, title FROM {schema}.books ORDER BY id")
    }
    for field, table, link in (("authors", "authors", "author"), ("tags", "tags", "tag"),
                               ("publisher", "publishers", "publisher"), ("series", "series", "series")):
        order = "v.name COLLATE NOCASE" if field == "tags" else "l.rowid"
        for key, value in db.execute(
                f"SELECT l.book, v.name FROM {schema}.books_{table}_link l "
                f"JOIN {schema}.{table} v ON v.id = l.{link} ORDER BY {order}"):
            docs[key][field].append(value)
    for key, comment in db.execute(f"SELECT book, text FROM {schema}.comments"):
        docs[key]["comments"] = comment or ""
    return docs


def _catalog(app, path, library):
    report("catalog")
    stamp = _catalog_stamp(path)
    with closing(_connect(app)) as db:
        db.execute("ATTACH DATABASE ? AS catalog", (path.as_uri() + "?mode=ro",))
        db.execute("BEGIN")
        if not _identity(db, path, library):
            raise MaintenanceError("empty")
        docs = _documents(db, "catalog")
    if _catalog_stamp(path) != stamp:
        raise MaintenanceError("changed")
    return stamp, docs


class _Index:
    def __init__(self):
        self.host = config.config_meilisearch_host.rstrip("/")
        self.uid = config.config_meilisearch_index or "books"
        if not re.fullmatch("[a-zA-Z0-9_-]+", self.uid):
            raise MaintenanceError("index")
        self.prefix = "/indexes/" + self.uid
        self.headers = meili._headers(config.config_meilisearch_api_key)

    def request(self, method, route, missing_ok=False, **kwargs):
        response = meili.requests.request(method, self.host + route, headers=self.headers,
                                          timeout=30, allow_redirects=False, **kwargs)
        if missing_ok and response.status_code == 404 and response.json().get("code") == "index_not_found":
            return None
        if not 200 <= response.status_code < 300:
            raise MaintenanceError("service")
        return response.json()

    def write(self, method, route, body, *, upload_progress=None):
        uid = self.request(method, route, json=body).get("taskUid")
        if type(uid) is not int:
            raise MaintenanceError("task")
        deadline = time.monotonic() + 600
        pause = 0.2
        while time.monotonic() < deadline:
            if upload_progress is None:
                report("wait_index")
            else:
                # Only previously acknowledged batches count while this job is queued.
                uploaded, total = upload_progress
                report("wait_index", uploaded, total, "documents")
            task = self.request("GET", "/tasks/" + str(uid))
            if task.get("indexUid") != self.uid or task.get("uid") != uid:
                raise MaintenanceError("task")
            if task.get("status") == "succeeded":
                return
            if task.get("status") not in ("enqueued", "processing"):
                raise MaintenanceError("task")
            time.sleep(pause)
            pause = min(2, pause * 2)
        raise MaintenanceError("timeout")

    def identity(self):
        info = self.request("GET", self.prefix, missing_ok=True)
        if info is None:
            return None
        if info.get("primaryKey") != "id" or info.get("uid") != self.uid or not info.get("createdAt"):
            raise MaintenanceError("index")
        return _digest([self.host, self.uid, info["createdAt"]]), info["updatedAt"]

    def snapshot(self, label="index"):
        report(label)
        identity = self.identity()
        if identity is None:
            return None, {}, 0
        stats = self.request("GET", self.prefix + "/stats")
        total = stats["numberOfDocuments"]
        if stats["isIndexing"] or type(total) is not int or total < 0:
            raise MaintenanceError("busy")
        hashes = {}
        report(label, 0, total or None, "documents")
        while len(hashes) < total:
            page = self.request("GET", self.prefix + "/documents", params={"offset": len(hashes), "limit": _CHUNK})
            if page["total"] != total or not page["results"] or page["offset"] != len(hashes):
                raise MaintenanceError("changed")
            for doc in page["results"]:
                key = doc.get("id")
                if type(key) is not int or key in hashes:
                    raise MaintenanceError("index")
                hashes[key] = _document_digest(doc)
            report(label, len(hashes), total, "documents")
        if len(hashes) != total or self.identity() != identity:
            raise MaintenanceError("changed")
        return identity, hashes, stats.get("numberOfEmbeddedDocuments")

    def create(self):
        self.write("POST", "/indexes", {"uid": self.uid, "primaryKey": "id"})
        self.write("PATCH", self.prefix + "/settings", _SETTINGS)


def _ownership(app, library, identity, current, remote, *, individual_review=False):
    """Legacy documents require exact matches, never just overlapping numeric IDs."""
    report("compare_index", checked=len(remote))
    if not identity:
        return set(), False
    with library_history.history(app) as db:
        captured = {}
        submitted = {}
        if db and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='submitted'").fetchone():
            for owner, key, digest in db.execute("SELECT library, book, digest FROM submitted WHERE target=?",
                                                (identity[0],)):
                if library != owner:
                    raise MaintenanceError("ownership")
                submitted[key] = digest
        if db and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='indexed'").fetchone():
            for owner, key, digest in db.execute("SELECT library, book, digest FROM indexed WHERE target=?",
                                                (identity[0],)):
                if library != owner:
                    raise MaintenanceError("ownership")
                captured[key] = digest
        known = {key for key in remote if remote[key] in (current.get(key), captured.get(key), submitted.get(key))}
        if db and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archived'").fetchone():
            for key in remote.keys() - known:
                if db.execute("SELECT 1 FROM archived WHERE library=? AND book=? AND digest=?",
                              (library, key, remote[key])).fetchone():
                    known.add(key)
    pending = remote.keys() - known
    if pending:
        for backup in library_history.snapshots(app, library):
            # Avoid reading full metadata for old IDs not in any backup.
            if not pending.intersection(row[0] for row in backup.execute("SELECT id FROM books")):
                continue
            docs = _documents(backup, "main")
            known.update(key for key in pending.intersection(docs) if remote[key] == _document_digest(docs[key]))
            pending = remote.keys() - known
            if not pending:
                break
    # Only manual, per-document review can inspect a wholly unverified index.
    # Cross-library history and collisions with live IDs still stop all callers.
    if pending.intersection(current) or (not individual_review and remote and not known and not captured):
        raise MaintenanceError("ownership")
    stale = known - current.keys()
    # Historical snapshots prove origin for a manual cleanup. Only documents
    # previously verified on this specific index qualify for automatic removal.
    return stale, all(captured.get(key) == remote[key] for key in stale)


def _save_batch(app, library, target, batch, current):
    # The next guard can abort even after Meilisearch has committed this batch.
    # Retain the last verified version separately until the remote check succeeds.
    with library_history.history(app, write=True) as db:
        db.execute("CREATE TABLE IF NOT EXISTS submitted "
                   "(target TEXT, library TEXT, book INTEGER, digest TEXT, PRIMARY KEY(target, book))")
        db.executemany("INSERT INTO submitted VALUES (?, ?, ?, ?) ON CONFLICT(target, book) "
                       "DO UPDATE SET digest=excluded.digest WHERE submitted.library=excluded.library",
                       ((target, library, key, current[key]) for key in batch))


def _remember(app, library, target, current, removed):
    with library_history.history(app, write=True) as db:
        db.execute("CREATE TABLE IF NOT EXISTS indexed "
                   "(target TEXT, library TEXT, book INTEGER, digest TEXT, PRIMARY KEY(target, book))")
        # Pending bulk removals must retain their proof of ownership until confirmed.
        db.executemany("DELETE FROM indexed WHERE target=? AND library=? AND book=?",
                       ((target, library, key) for key in removed))
        db.executemany("INSERT INTO indexed VALUES (?, ?, ?, ?) ON CONFLICT(target, book) "
                       "DO UPDATE SET digest=excluded.digest WHERE indexed.library=excluded.library "
                       "AND indexed.digest!=excluded.digest",
                       ((target, library, key, value) for key, value in current.items()))
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='submitted'").fetchone():
            # Keep intermediate versions of stale documents awaiting explicit review.
            db.executemany("DELETE FROM submitted WHERE target=? AND library=? AND book=?",
                           ((target, library, key) for key in current.keys() | set(removed)))
    library_history.remember_ids(app, library, current)


def reconcile(action="scan", approved=None):
    """Return public counts and a private preview fingerprint. Scans make no changes."""
    if action not in ("scan", "sync", "rebuild"):
        raise MaintenanceError("invalid")
    if not meili.is_enabled() or config.config_use_google_drive:
        raise MaintenanceError("disabled")
    app = Path(ub.app_DB_path).resolve(strict=True)
    path = (Path(config.config_calibre_dir) / "metadata.db").resolve(strict=True)
    library = config.config_calibre_uuid
    stamp, docs = _catalog(app, path, library)
    current = {key: _document_digest(doc) for key, doc in docs.items()}
    client = _Index()
    identity, remote, embedded = client.snapshot()
    stale, bound = _ownership(app, library, identity, current, remote)
    unknown = remote.keys() - current.keys() - stale
    missing = current.keys() - remote.keys()
    changed = {key for key in current.keys() & remote.keys() if current[key] != remote[key]}
    bulk = bool(stale) and (not bound or len(stale) > 50 or len(stale) * 10 > len(remote) - len(unknown))
    plan = _digest([client.host, client.uid, identity, library, stamp, current, remote, sorted(stale)])
    result = dict(library=len(docs), indexed=len(remote), embedded=embedded, missing=len(missing),
                  changed=len(changed), stale=len(stale), unknown=len(unknown), uploaded=0, removed=0,
                  needs_confirmation=bulk)
    report("compare_index", checked=len(remote), missing=len(missing), unknown=len(unknown))
    if action == "scan":
        return result, plan
    if approved is not None and approved != plan:
        raise MaintenanceError("changed")
    if action == "rebuild" and approved is None:
        raise MaintenanceError("confirmation")

    def guard():
        if (library != config.config_calibre_uuid or not meili.is_enabled()
                or config.config_use_google_drive
                or path != (Path(config.config_calibre_dir) / "metadata.db").resolve(strict=True)
                or client.host != config.config_meilisearch_host.rstrip("/")
                or client.uid != (config.config_meilisearch_index or "books")
                or _catalog_stamp(path) != stamp):
            raise MaintenanceError("changed")

    guard()
    if client.identity() != identity:
        raise MaintenanceError("changed")
    if identity is None:
        client.create()
        identity = client.identity()
        if identity is None:
            raise MaintenanceError("index")
    upload = sorted(current if action == "rebuild" else missing | changed)
    for start in range(0, len(upload), _CHUNK):
        guard()
        if start:
            latest = client.identity()
            if latest is None or latest[0] != identity[0]:
                raise MaintenanceError("changed")
        batch = upload[start:start + _CHUNK]
        report("upload_index", start, len(upload), "documents", uploaded=start)
        client.write("POST", client.prefix + "/documents", [docs[k] for k in batch],
                     upload_progress=(start, len(upload)))
        _save_batch(app, library, identity[0], batch, current)
        report("upload_index", start + len(batch), len(upload), "documents", uploaded=start + len(batch))

    def verify(expected):
        snapshot, actual, coverage = client.snapshot("verify_index")
        if not snapshot or snapshot[0] != identity[0] or actual != expected:
            raise MaintenanceError("verify")
        guard()
        return snapshot, coverage

    expected = dict(remote)
    expected.update(current)
    if upload:
        identity, embedded = verify(expected)
    if stale and (not bulk or approved is not None):
        # Re-open using current settings after any asynchronous uploads.
        if _catalog(app, path, library)[0] != stamp:
            raise MaintenanceError("changed")
        if client.identity() != identity:
            raise MaintenanceError("changed")
        guard()
        report("remove_index", 0, len(stale), "documents")
        client.write("POST", client.prefix + "/documents/delete-batch", sorted(stale))
        for key in stale:
            del expected[key]
        identity, embedded = verify(expected)
        result.update(removed=len(stale), stale=0, needs_confirmation=False)
    guard()
    _remember(app, library, identity[0], current, stale if result["removed"] else ())
    result.update(indexed=len(expected), uploaded=len(upload), embedded=embedded, missing=0, changed=0)
    report("verify_index", checked=len(expected), uploaded=len(upload), removed=result["removed"], unknown=len(unknown))
    return result, None
