"""Reconcile the complete local catalog with a single dedicated Meilisearch index."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import time

from . import config, library_history, meili_alias_sync, search_meilisearch as meili, ub
from .database_maintenance import MaintenanceError, _catalog_stamp, _connect, _identity
from .task_progress import report
from .search_language import project_documents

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


def _documents(db, schema, *, legacy=False):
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
            if not legacy and field == "authors" and value == "Unknown":
                continue
            docs[key][field].append(value)
    for key, comment in db.execute(f"SELECT book, text FROM {schema}.comments"):
        docs[key]["comments"] = comment or ""
    if not legacy:
        project_documents(db, schema, docs)
    return docs


def _snapshot_digests(db, keys=None):
    """Match exact documents from before language projection or unsigned author filtering."""
    docs = _documents(db, "main", legacy=True)
    selected = docs.keys() if keys is None else docs.keys() & keys
    digests = {key: {_document_digest(docs[key])} for key in selected}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='books_languages_link'").fetchone():
        project_documents(db, "main", docs)
        for key in selected:
            digests[key].add(_document_digest(docs[key]))
            if "Unknown" in docs[key]["authors"]:
                docs[key]["authors"] = [name for name in docs[key]["authors"] if name != "Unknown"]
                digests[key].add(_document_digest(docs[key]))
    return digests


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

    def write(self, method, route, body, *, upload_progress=None, submitted=None):
        uid = self.request(method, route, json=body).get("taskUid")
        if type(uid) is not int:
            raise MaintenanceError("task")
        if submitted is not None:
            submitted(uid)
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
            digests = _snapshot_digests(backup, pending)
            known.update(key for key, values in digests.items() if remote[key] in values)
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


def _vector_target():
    if getattr(config, "ai_search_enabled", False):
        return getattr(config, "ai_embedder_name", None) or "ollama"
    return None


def _vector_state(row, name):
    vector = row["_vectors"][name]
    if not isinstance(vector["embeddings"], list) or type(vector["regenerate"]) is not bool:
        raise MaintenanceError("verify")
    return bool(vector["embeddings"]), vector["regenerate"]


def _vector_gaps(client, remote, name, count, filtered):
    """Read missing IDs and regeneration flags, never retain embeddings."""
    seen, gaps = set(), {}
    total = len(remote) - count if filtered else len(remote)
    while len(seen) < total:
        params = dict(limit=_CHUNK, offset=len(seen), fields="id,_vectors", retrieveVectors="true")
        if filtered:
            params["filter"] = "_vectors.{} NOT EXISTS".format(name)
        page = client.request("GET", client.prefix + "/documents", params=params)
        if page["total"] != total or page["offset"] != len(seen) or not page["results"]:
            raise MaintenanceError("verify")
        for row in page["results"]:
            key = row["id"]
            if type(key) is not int or key not in remote or key in seen:
                raise MaintenanceError("verify")
            seen.add(key)
            present, regenerate = _vector_state(row, name)
            if not present:
                gaps[key] = regenerate
    if len(seen) != total or len(gaps) != len(remote) - count:
        raise MaintenanceError("verify")
    return gaps


def _coverage(client, identity, remote, current, count, name, result, label="scan_vectors"):
    """Global index stats are only a shortcut if the target is the sole embedder."""
    result["vector_repairable"] = 0
    if name is None:
        result.update(vector_status="disabled", vector_missing=None, embedded=count)
        return {}
    report(label)
    result.update(vector_status="unavailable", vector_missing=None, embedded=None)
    if not identity or type(count) is not int or not 0 <= count <= len(remote):
        return {}
    try:
        settings = client.request("GET", client.prefix + "/settings/embedders")
        if (not isinstance(settings, dict) or set(settings) != {name}
                or settings[name]["source"] != "ollama" or not re.fullmatch(r"[a-zA-Z0-9_-]+", name)):
            return {}
        try:
            gaps = _vector_gaps(client, remote, name, count, filtered=True)
        except MaintenanceError as error:
            if str(error) != "service":
                raise
            # Older Meilisearch versions may not support the vector existence filter.
            gaps = _vector_gaps(client, remote, name, count, filtered=False)
    except (MaintenanceError, OSError, ValueError, TypeError, KeyError):
        return {}
    if client.identity() != identity:
        raise MaintenanceError("changed")
    local = {key: flag for key, flag in gaps.items() if key in current}
    result.update(vector_status="missing" if local else "ok", vector_missing=len(local),
                  vector_repairable=sum(current[key] == remote[key] for key in local),
                  embedded=len(current.keys() & remote.keys()) - len(local))
    return local


def _write_vectors(client, identity, current, target, keys, value, guard):
    # PUT is an upsert. Verify that each target still exists, has the original
    # metadata, and has no vector, including after the first asynchronous write.
    for key in keys:
        row = client.request("GET", client.prefix + "/documents/" + str(key), params={"retrieveVectors": "true"})
        present, _ = _vector_state(row, target)
        if present or _document_digest({k: v for k, v in row.items() if k != "_vectors"}) != current[key]:
            raise MaintenanceError("changed")
    guard()
    if client.identity() != identity:
        raise MaintenanceError("changed")
    client.write("PUT", client.prefix + "/documents", [{"id": key, "_vectors": {target: value}} for key in keys])
    latest = client.identity()
    if not latest or latest[0] != identity[0]:
        raise MaintenanceError("changed")
    return latest


def _intake_index(intake, current, remote):
    for key, row in intake.items():
        if key not in current:
            continue
        if key not in remote:
            row["index"] = "missing"
        else:
            row["index"] = "ok" if remote[key] == current[key] else "stale"


def _intake_vectors(intake, client, current, target, status, gaps):
    """Counts include manual vectors. Inspect just this intake, without attempting repairs."""
    keys = []
    for key, row in intake.items():
        if status in ("disabled", "unavailable"):
            row["vector"] = status
        elif row["index"] != "ok":
            row["vector"] = row["index"]
        elif key in gaps:
            row["vector"] = "missing"
        else:
            keys.append(key)
    for start in range(0, len(keys), 32):
        batch = keys[start:start + 32]
        params = dict(ids=",".join(map(str, batch)), limit=len(batch), retrieveVectors="true")
        try:
            page = client.request("GET", client.prefix + "/documents", params=params)
            docs = {doc["id"]: doc for doc in page["results"]}
            if (len(docs) != page["total"] or len(docs) != len(page["results"])
                    or any(type(key) is not int or key not in batch for key in docs)):
                continue
        except (MaintenanceError, OSError, ValueError, TypeError, KeyError):
            # A failed optional read must not requeue the successful sync.
            continue
        for key in batch:
            row = intake[key]
            if key not in docs:
                row.update(index="missing", vector="missing")
                continue
            doc = docs[key]
            if _document_digest({k: v for k, v in doc.items() if k != "_vectors"}) != current[key]:
                row.update(index="stale", vector="stale")
                continue
            try:
                present, automatic = _vector_state(doc, target)
            except (MaintenanceError, TypeError, KeyError):
                continue
            row["vector"] = ("ok" if automatic else "manual") if present else "missing"


def retry_safe(result):
    """Exclude deletion, unowned documents and full index/vector recovery from a retry."""
    pending = result["missing"] + result["changed"] + result["vector_repairable"]
    return (result["indexed"] > 0 and not result["stale"] and not result["unknown"]
            and not result["needs_confirmation"] and pending < result["library"]
            and result["vector_status"] != "unavailable")


def reconcile(action="scan", approved=None, *, intake=None, retry_guard=None):
    """Return counts and a preview fingerprint. Optionally fill private per-book intake rows."""
    intake = intake or {}
    for row in intake.values():
        row.update(index="unavailable", vector="unavailable")
    if action not in ("scan", "sync", "rebuild", "repair"):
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
    result = dict(library=len(docs), indexed=len(remote), embedded=embedded, missing=len(missing),
                  changed=len(changed), stale=len(stale), unknown=len(unknown), uploaded=0, removed=0,
                  needs_confirmation=bulk, repaired=0)
    report("compare_index", checked=len(remote), missing=len(missing), unknown=len(unknown))
    target = _vector_target()
    gaps = _coverage(client, identity, remote, current, embedded, target, result)
    report("scan_aliases")
    aliases = meili_alias_sync.preview(client, identity, app, library, docs)
    result.update(aliases_changed=aliases.changed, aliases_updated=0,
                  aliases_recoverable=int(aliases.pending is not None))
    plan = _digest([client.host, client.uid, identity, library, stamp, current, remote, sorted(stale),
                    target, result["vector_status"], gaps, aliases])
    if action == "scan":
        _intake_index(intake, current, remote)
        _intake_vectors(intake, client, current, target, result["vector_status"], gaps)
        report("scan_aliases", checked=len(remote), missing=len(missing), unknown=len(unknown),
               aliases_changed=aliases.changed, aliases_updated=0)
        return result, plan
    if approved is not None and approved != plan:
        raise MaintenanceError("changed")
    if retry_guard is not None:
        if action != "sync" or approved is None or not retry_safe(result):
            raise MaintenanceError("confirmation")
        # After an upload, coverage may change. Never repair a newly discovered gap
        # or request a second embedding for a document we are about to upload.
        approved_gaps = {key for key in gaps if current[key] == remote[key]}
    if action in ("rebuild", "repair") and approved is None:
        raise MaintenanceError("confirmation")

    def guard():
        if retry_guard is not None:
            retry_guard()
        if (library != config.config_calibre_uuid or not meili.is_enabled() or target != _vector_target()
                or config.config_use_google_drive
                or path != (Path(config.config_calibre_dir) / "metadata.db").resolve(strict=True)
                or client.host != config.config_meilisearch_host.rstrip("/")
                or client.uid != (config.config_meilisearch_index or "books")
                or _catalog_stamp(path) != stamp):
            raise MaintenanceError("changed")

    guard()
    if client.identity() != identity:
        raise MaintenanceError("changed")
    _intake_index(intake, current, remote)

    def verify(expected):
        snapshot, actual, coverage = client.snapshot("verify_index")
        if not snapshot or snapshot[0] != identity[0]:
            raise MaintenanceError("verify")
        _intake_index(intake, current, actual)
        if actual != expected:
            raise MaintenanceError("verify")
        guard()
        return snapshot, coverage

    def repair(expected, identity, gaps):
        eligible = sorted(key for key in gaps if current[key] == expected[key])
        if not eligible:
            return identity, gaps
        report("repair_vectors", 0, len(eligible), "documents")
        # Keep batches below the older Ollama extractor's 40-request buffer.
        for start in range(0, len(eligible), 32):
            batch = eligible[start:start + 32]
            # An empty automatic vector with an unchanged document template is
            # otherwise ignored by Meilisearch. Reset only those empty entries.
            reset = [key for key in batch if gaps[key]]
            if reset:
                identity = _write_vectors(client, identity, current, target, reset, None, guard)
            identity = _write_vectors(client, identity, current, target, batch, {"regenerate": True}, guard)
            report("repair_vectors", start + len(batch), len(eligible), "documents")
        identity, count = verify(expected)
        remaining = _coverage(client, identity, expected, current, count, target, result, "verify_vectors")
        if result["vector_missing"] is not None:
            result["repaired"] = len(set(eligible) - remaining.keys())
        report("verify_vectors", repaired=result["repaired"], aliases_changed=aliases.changed, aliases_updated=0)
        return identity, remaining

    if action == "repair":
        identity, gaps = repair(remote, identity, gaps)
        _intake_vectors(intake, client, current, target, result["vector_status"], gaps)
        return result, None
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
    result.update(indexed=len(expected), uploaded=len(upload), missing=0, changed=0)
    if upload or result["removed"]:
        gaps = _coverage(client, identity, expected, current, embedded, target, result)
        if retry_guard is not None:
            gaps = {key: value for key, value in gaps.items() if key in approved_gaps}
    identity, gaps = repair(expected, identity, gaps)
    if aliases.changed:
        report("sync_aliases", aliases_changed=aliases.changed)
    updated = meili_alias_sync.apply(client, identity, app, library, aliases, guard)
    _intake_vectors(intake, client, current, target, result["vector_status"], gaps)
    result.update(aliases_changed=0, aliases_updated=updated, aliases_recoverable=0)
    report("verify_index", checked=len(expected), uploaded=len(upload), removed=result["removed"],
           unknown=len(unknown), repaired=result["repaired"], aliases_changed=0, aliases_updated=updated)
    return result, None
