"""Book-level receipts from the daily worker. Never enqueue thumbnail or search jobs."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from scripts.intake_status import Store
from .. import content_thumbs as thumbs
from ..database_maintenance import MaintenanceError, _connect
from .archive_check import _comparison
from . import intake_creators


HISTORY_BATCHES = 90


def _event(row):
    return row["kind"] == "new" or (row["kind"] == "source" and not row.get("reused"))


def _revision(path):
    try:
        return list(thumbs.source_revision(path)) if path else None
    except FileNotFoundError:
        return None


def _books(directory, library):
    with closing(_connect(directory / "metadata.db")) as db:
        if db.execute("SELECT uuid FROM library_id").fetchall() != [(library,)]:
            raise MaintenanceError("library")
        column = db.execute("SELECT id FROM custom_columns WHERE label='pages' AND datatype='int'").fetchone()
        pages = dict(db.execute("SELECT book,value FROM custom_column_%d" % int(column[0]))) if column else {}
        rows = db.execute("""
            SELECT b.id,b.uuid,b.path,b.has_cover,d.name,lower(d.format),d.uncompressed_size
            FROM books b LEFT JOIN data d ON d.book=b.id
            ORDER BY b.id, CASE lower(d.format) WHEN 'cbz' THEN 0 WHEN 'zip' THEN 1 ELSE 2 END,d.format
        """)
        last = None
        for book, uid, folder, cover, name, fmt, size in rows:
            if book == last:
                continue
            last = book
            path = None
            if name and fmt:
                path = directory / folder / (name + "." + fmt)
                if not path.resolve().is_relative_to(directory):
                    raise MaintenanceError("library")
            yield book, path, dict(uuid=uid, fmt=fmt, revision=_revision(path), has_cover=cover,
                                   expected_size=size, expected_pages=pages.get(book))


class Batch:
    """One current result per book. Only changed receipts are published after the final guard."""

    def __init__(self, app, directory, library, cache=None):
        app = Path(app).resolve(strict=True)
        self.path = app.with_name("." + app.name + ".intake.db")
        if self.path.is_symlink() or (self.path.exists() and self.path.stat().st_nlink != 1):
            raise MaintenanceError("library")
        self.library = library
        self.directory = Path(directory).resolve(strict=True)
        self.batch = datetime.now(timezone.utc).isoformat()
        self.items, self.pending = {}, {}
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS intake (library TEXT, book INTEGER, signature TEXT, "
                       "receipt TEXT, PRIMARY KEY(library,book))")
            db.execute("CREATE TABLE IF NOT EXISTS intake_archives (library TEXT, book INTEGER, signature TEXT, "
                       "pages INTEGER, sha256 TEXT, PRIMARY KEY(library,book))")
            self.archives = {book: (sig, pages, sha) for book, sig, pages, sha in db.execute(
                "SELECT book,signature,pages,sha256 FROM intake_archives WHERE library=?", (library,))}
            old = {book: (sig, receipt) for book, sig, receipt in db.execute(
                "SELECT book,signature,receipt FROM intake WHERE library=?", (library,))}
            self.migrate = not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                          "AND name='intake_history'").fetchone()
        self.baseline = not old
        book = None
        for book, path, current in _books(self.directory, library):
            signature = json.dumps(current)
            prior, receipt = old.pop(book, (None, "{}"))
            previous = json.loads(receipt)
            if prior == signature and not previous.get("retry"):
                continue
            if self.baseline:
                same = False
                row = {"kind": "baseline"}
                if cache and current["fmt"] in ("cbz", "zip") and current["revision"]:
                    folder = thumbs.content_book_dir(cache, book, create=False)
                    proof = thumbs._proof(str(Path(folder) / thumbs.ARCHIVE_PROOF))
                    if proof.get("revision") == current["revision"]:
                        row["sha256"] = proof["sha256"]
            else:
                before = json.loads(prior) if prior else {}
                new = not before or before["uuid"] != current["uuid"]
                same = not new and before["revision"] == current["revision"] and before["fmt"] == current["fmt"]
                cbz = current["fmt"] in ("cbz", "zip")
                retry = prior == signature
                kind = "new" if new else "metadata" if same else "source"
                if retry:
                    kind = previous["kind"]
                row = dict(current, batch=previous["batch"] if retry else self.batch, kind=kind,
                           cover="unavailable" if current["has_cover"] else "missing",
                           thumbnails="unavailable" if cbz else "not_applicable",
                           index="unavailable", vector="unavailable", archive="incomplete" if cbz else "not_applicable",
                           check_archive=cbz, move=not new, previous_sha256=None if new else previous.get("sha256"))
                if not cbz:
                    row["size"] = current["revision"][3] if current["revision"] else None
                    row["size_status"] = ("missing" if row["size"] is None
                                          else _comparison(current["expected_size"], row["size"]))
                    row["pages_status"] = "not_applicable"
                else:
                    saved, pages, sha = self.archives.get(book, (None, None, None))
                    if same and previous.get("archive") == "ok":
                        saved, pages, sha = signature, previous["pages"], previous["sha256"]
                    if saved == signature and current["revision"]:
                        size = current["revision"][3]
                        row.update(check_archive=False, archive="ok", pages=pages, size=size,
                                   pages_status=_comparison(current["expected_pages"], pages),
                                   size_status=_comparison(current["expected_size"], size),
                                   sha256=sha, checked_pages=0, reused=sha == row["previous_sha256"])
                self.items[book] = row
            self.pending[book] = (signature, receipt, row, path, current["revision"], same)
        self.removed = old
        if book is None:
            raise MaintenanceError("empty")

    def checkpoint(self, book):
        """Only save verified bytes. Downstream jobs still require a committed receipt."""
        row = self.items[book]
        if row["archive"] != "ok":
            return
        saved = (self.pending[book][0], row["pages"], row["sha256"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO intake_archives VALUES (?,?,?,?,?)", (self.library, book, *saved))
        self.archives[book] = saved

    def processing(self, creators, guard):
        store = Store(self.path, self.library)
        if getattr(creators.cli_param, "settings_path", None):
            changes = intake_creators.collect(creators.location(), creators.sidecar("discovery"), store.books,
                                             library=self.directory, edits=creators.sidecar("edits"))
        else:
            changes = {key: dict(creator="unavailable", discovery="unavailable") for key in store.books}
        for key, change in changes.items():
            receipt = store.receipts[key]
            if store.books[key]["fmt"] != "cbz":
                change["tags"] = "not_applicable"
            elif receipt["kind"] != "baseline" and receipt.get("archive") != "ok":
                change["tags"] = "blocked"
            elif receipt.get("processing", {}).get("tags") in (None, "blocked"):
                change["tags"] = "pending"
        guard()
        report = store.publish(changes, guard=guard)
        # Share the committed revision with the inbox instead of decoding the library twice.
        for key, change in changes.items():
            store.receipts[key].setdefault("processing", {}).update(change)
        self.processed_store = store
        return report

    def _publish_history(self, db, events, ended):
        if self.migrate:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE intake_history (library TEXT, batch TEXT, book INTEGER, kind TEXT, "
                       "receipt TEXT, PRIMARY KEY(library,batch,book))")
            db.execute("CREATE UNIQUE INDEX intake_current ON intake_history(library,book) WHERE receipt IS NULL")
            for library, key, raw in db.execute("SELECT library,book,receipt FROM intake"):
                record = json.loads(raw)
                if _event(record):
                    db.execute("INSERT INTO intake_history VALUES (?,?,?,?,NULL)",
                               (library, record["batch"], key, record["kind"]))
        # Active history reads the live receipt, including later tag and creator updates.
        db.executemany("UPDATE intake_history SET receipt=? WHERE library=? AND book=? AND receipt IS NULL",
                       ((json.dumps(snapshot), self.library, key) for snapshot, key in ended))
        db.executemany("INSERT INTO intake_history VALUES (?,?,?,?,NULL)", events)
        if events or self.migrate:
            db.execute("DELETE FROM intake_history WHERE library=? AND batch IN "
                       "(SELECT DISTINCT batch FROM intake_history WHERE library=? "
                       "ORDER BY batch DESC LIMIT -1 OFFSET ?)", (self.library, self.library, HISTORY_BATCHES))

    def finish(self, guard):
        report = dict(batch=self.batch, baseline=len(self.pending) if self.baseline else 0,
                      checked=len(self.items), new=0, ok=0, issues=0, removed=len(self.removed))
        updates = []
        events = []
        ended = [(dict(json.loads(raw), history_end="removed"), book)
                 for book, (_, raw) in self.removed.items()]
        for book, (signature, prior, row, path, revision, same) in self.pending.items():
            if not self.baseline:
                if _revision(path) != revision:
                    raise MaintenanceError("changed")
                previous = json.loads(prior)
                if row["batch"] == self.batch and _event(row):
                    events.append((self.library, self.batch, book, row["kind"]))
                    if previous:
                        reason = "removed" if row["kind"] == "new" else "replaced"
                        ended.append((dict(previous, history_end=reason), book))
                if "processing" in previous and row["move"]:
                    if same or row.get("reused"):
                        row["processing"] = previous["processing"]
                    elif previous["processing"].get("tags") == "done":
                        row["processing"] = {"tags": "changed"}
                report["new"] += int(row["kind"] == "new" and row["batch"] == self.batch)
                fields = ("archive", "size_status", "pages_status", "cover", "thumbnails", "index", "vector")
                checks = [row.get(key, "unavailable") for key in fields]
                ok = all(value in ("ok", "not_applicable") for value in checks)
                report["ok" if ok else "issues"] += 1
                retryable = ("unavailable", "stale", "disabled", "missing")
                row["retry"] = (row["archive"] in ("incomplete", "read_error", "changed", "disabled")
                                or (row["archive"] in ("ok", "not_applicable")
                                    and (any(value in retryable for value in checks[4:])
                                         or (bool(row["has_cover"]) and row["cover"] != "ok"))))
                last_check = previous.pop("checked_at", self.batch)
                row["checked_at"] = last_check if previous == row else self.batch
            encoded = json.dumps(row, sort_keys=True)
            if encoded != prior or self.baseline:
                updates.append((self.library, book, signature, encoded))
        guard()
        if updates or self.removed or self.archives or self.migrate:
            with closing(sqlite3.connect(self.path)) as db, db:
                self._publish_history(db, events, ended)
                if self.archives:
                    db.execute("DELETE FROM intake_archives WHERE library=?", (self.library,))
                db.executemany("DELETE FROM intake WHERE library=? AND book=?",
                               ((self.library, book) for book in self.removed))
                db.executemany("INSERT OR REPLACE INTO intake VALUES (?,?,?,?)", updates)
                guard()
        return report
