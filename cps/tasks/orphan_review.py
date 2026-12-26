"""Explicit single-book quarantine. Never entered from a scheduled job."""
from contextlib import closing
import json
import os
from pathlib import Path
import uuid

from flask import abort, request

from .. import cache_maintenance as cache, config, constants, library_history, meili_sync as search, snapshots, ub
from ..database_maintenance import MaintenanceError, _catalog_stamp, _connect, _identity, _verify
from ..services.worker import CalibreTask
from ..task_progress import report
from .library_maintenance import Panel


def _require(ok):
    if not ok:
        raise MaintenanceError("changed")


def _fingerprint(folder):
    _require(folder.resolve(strict=True) == folder and folder.is_dir())
    files = {}
    for path in folder.iterdir():
        if path.name not in cache.PAGE_METADATA_FILES and not cache._PAGE.fullmatch(path.name):
            raise MaintenanceError("unsupported")
        signature = snapshots._regular(path)
        files[path.name] = (signature, snapshots._sha(path))
        _require(signature == snapshots._regular(path))
        report("fingerprint", len(files), unit="files")
    return files


def _document(client, bid):
    doc = client.request("GET", client.prefix + "/documents/" + str(bid), params={"retrieveVectors": "true"})
    _require(doc.get("id") == bid)
    return doc


def _context():
    if config.config_use_google_drive or not all((ub.app_DB_path, config.config_calibre_dir,
                                                  config.config_calibre_uuid, constants.CACHE_DIR)):
        raise MaintenanceError("library")
    app = Path(ub.app_DB_path).resolve(strict=True)
    catalog = (Path(config.config_calibre_dir) / "metadata.db").resolve(strict=True)
    root = Path(constants.CACHE_DIR).absolute()
    if root.resolve() != root or root in catalog.parents or catalog.parent in root.parents:
        raise MaintenanceError("library")
    return app, catalog, _catalog_stamp(catalog), config.config_calibre_uuid, root, search.meili.is_enabled()


def _review(bid=None, approved=None):
    context = _context()
    app, catalog, _, library, root, enabled = context
    unknown = set()
    with closing(_connect(app)) as db:
        db.execute("ATTACH DATABASE ? AS catalog", (catalog.as_uri() + "?mode=ro",))
        if not _identity(db, catalog, library):
            raise MaintenanceError("empty")
        _verify(db, "catalog")
        live = {row[0] for row in db.execute("SELECT id FROM catalog.books")}
        cache._inventory(db, root, live, library_history.known_ids(app, library), unknown_ids=unknown)
        covers = {r[0] for r in db.execute("SELECT entity_id FROM thumbnail WHERE type=?",
                                          (constants.THUMBNAIL_TYPE_COVER,))}
    documents = set()
    client = identity = None
    if enabled:
        _, books = search._catalog(app, catalog, library)
        current = {key: search._document_digest(doc) for key, doc in books.items()}
        client = search._Index()
        identity, remote, embedded = client.snapshot()
        stale, _ = search._ownership(app, library, identity, current, remote, individual_review=True)
        documents = remote.keys() - current.keys() - stale
    _require(context == _context())
    candidates = unknown | documents
    if bid is None:
        keys = sorted((key for key in candidates if type(key) is int and 0 < key <= 2**53 - 1),
                      key=lambda key: (key in covers, key))
        return dict(total=len(candidates), items=[dict(book=key, cache=key in unknown, index=key in documents,
                                                      cover=key in covers) for key in keys[:200]]), None

    _require(bid in candidates and bid not in live)
    if bid in covers:
        # Shared or unregistered cover names cannot safely be attributed to this book.
        raise MaintenanceError("unsupported")
    folder = root / constants.CACHE_TYPE_CONTENT_THUMBS / "books" / format(bid // 1000, "03d") / str(bid)
    files = _fingerprint(folder) if bid in unknown else None
    doc = None
    if bid in documents:
        doc = _document(client, bid)
        _require(search._document_digest({k: v for k, v in doc.items() if k != "_vectors"}) == remote[bid])
        if embedded and "_vectors" not in doc:
            raise MaintenanceError("unsupported")
    plan = (bid, context, files, identity, search._digest(doc))
    if approved is None:
        return dict(book=bid, title=str((doc or {}).get("title") or "")[:256],
                    pages=len(set(files or {}) - cache.PAGE_METADATA_FILES),
                    size=sum(signature[2] for signature, _ in (files or {}).values()),
                    cache=files is not None, index=doc is not None), plan

    _require(plan == approved)

    def guard():
        if doc is not None:
            _require(client.identity() == identity and client.host == config.config_meilisearch_host.rstrip("/")
                     and client.uid == (config.config_meilisearch_index or "books")
                     and search._digest(_document(client, bid)) == plan[-1])
        _require(context == _context())

    guard()
    report("archive")
    target = _archive(root, bid, library, folder, files, doc, identity, guard)
    if doc is not None:
        _require(search._digest(json.loads((target / "document.json").read_bytes())) == plan[-1])
        guard()
        report("remove_index", 0, 1, "documents")
        client.write("POST", client.prefix + "/documents/delete-batch", [bid])
        final, after, _ = client.snapshot("verify_index")
        _require(final and final[0] == identity[0] and bid not in after)
    return dict(book=bid, location=str(target.relative_to(root))), None


def _store(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    _require(json.loads(path.read_bytes()) == data)


def _persist_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _archive(root, bid, library, folder, files, doc, identity, guard):
    target = root.parent
    for part in (root.name, "recovered-legacy", str(bid)):
        target = target / part
        target.mkdir(mode=0o700, exist_ok=True)
        _require(target.resolve(strict=True) == target and target.is_dir())
        _persist_directory(target.parent)
    target = target / uuid.uuid4().hex
    target.mkdir(mode=0o700)
    _persist_directory(target.parent)
    _store(target / "manifest.json", dict(book=bid, library=library, index=identity[0] if doc else None,
                                         document=search._digest(doc) if doc else None,
                                         files={name: value[1] for name, value in (files or {}).items()}))
    if doc is not None:
        _store(target / "document.json", doc)
    _persist_directory(target)
    if files is not None:
        _require(_fingerprint(folder) == files)
        guard()
        _require(not os.path.lexists(target / "pages"))
        folder.rename(target / "pages")
        _persist_directory(target)
        _persist_directory(folder.parent)
        _require(_fingerprint(target / "pages") == files)
    return target


class ReviewTask(CalibreTask):
    def __init__(self, action, owner, approved):
        super().__init__("")
        self.action, self.owner, self.approved = action, owner, approved
        self.bid = request.get_json().get("book")
        if action != "list" and (type(self.bid) is not int or not 0 < self.bid <= 2**53 - 1):
            abort(400)
        if action == "quarantine" and (not approved or approved[0] != self.bid):
            abort(409)

    @property
    def name(self):
        return "Unverified library items · " + self.action

    @property
    def is_cancellable(self):
        return False

    def run(self, worker_thread):
        plan = None
        try:
            result, plan = _review(None if self.action == "list" else self.bid, self.approved)
        except MaintenanceError as exc:
            result = dict(error=str(exc))
        except Exception:
            result = dict(error="unavailable")
        self.approved = None
        review_panel.finish(self, result, plan)
        if "error" in result:
            self._handleError("Quarantine review stopped")
        else:
            self._handleSuccess()


review_panel = Panel(ReviewTask, ("quarantine",))


def endpoint():
    if config.config_use_google_drive:
        abort(400)
    return review_panel.endpoint(("list", "scan", "quarantine"))
