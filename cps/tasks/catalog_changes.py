"""Compare completed daily database snapshots without opening any book files."""
from contextlib import closing
import logging
import shutil

from .. import snapshots
from . import maintenance_history


_log = logging.getLogger(__name__)
_FIELDS = ("languages", "tags", "sources")


def _catalog(app, library, label):
    folder = snapshots.snapshot_folder(app, label)
    path = folder / "metadata.db"
    manifest = snapshots._manifest(folder, library)
    if (not manifest or snapshots._inspect(folder, library, False)["valid"] is not True
            or snapshots._sha(path) != manifest["hashes"]["metadata.db"]):
        raise ValueError("Unverified catalog")

    # The format signature only detects metadata changes, not byte replacements.
    with closing(snapshots._open(path)) as db:
        if db.execute("SELECT uuid FROM library_id").fetchall() != [(library,)]:
            raise ValueError("Wrong library")
        ids = dict(db.execute("SELECT id, uuid FROM books"))
        books = {uid: (set(), set(), set()) for uid in ids.values()}
        if (not books or len(books) != manifest["books"] or len(books) != len(ids)
                or not all(books)):
            raise ValueError("Missing or ambiguous book identity")
        queries = (
            "SELECT l.book, v.lang_code FROM books_languages_link l LEFT JOIN languages v ON v.id=l.lang_code",
            "SELECT l.book, t.name FROM books_tags_link l LEFT JOIN tags t ON t.id=l.tag",
            "SELECT book, format, name, uncompressed_size FROM data",
        )
        for field, sql in enumerate(queries):
            for book, *values in db.execute(sql):
                if None in values:
                    raise ValueError("Incomplete book data")
                books[ids[book]][field].add(tuple(values))
        return books


def _changes(app, library, report):
    label = report["backup_snapshot"]
    previous = next((run for run in reversed(maintenance_history.history(app, library))
                     if run["time"][:10] < report["time"][:10] and not run["errors"]
                     and not run.get("running") and (run.get("backup_snapshot") or run.get("backup"))), None)
    if not previous:
        return {"status": "baseline"}

    old = previous.get("backup_snapshot") or previous["backup"]
    result = dict(status="ok", since=previous["time"][:10], added=0, removed=0, languages=0, tags=0, sources=0)
    # Today's database phase has already verified the pair and compared both databases.
    if old == label:
        return result
    with snapshots.lock:
        before = _catalog(app, library, old)
        after = _catalog(app, library, label)
    shared = before.keys() & after.keys()
    result.update(added=len(after) - len(shared), removed=len(before) - len(shared))
    for index, field in enumerate(_FIELDS):
        result[field] = sum(before[uid][index] != after[uid][index] for uid in shared)
    return result


def record(app, library, catalog, report):
    """Optional telemetry cannot turn a completed maintenance job into a failure."""
    free = {}
    for key, path in (("app", app), ("library", catalog)):
        try:
            free[key] = shutil.disk_usage(path).free
        except (OSError, ValueError, TypeError):
            continue
    if free:
        report["disk_free"] = free
    if report.get("backup_snapshot"):
        try:
            report["catalog_changes"] = _changes(app, library, report)
        except Exception:
            report["catalog_changes"] = {"status": "unavailable"}
            _log.warning("Daily catalog comparison unavailable")
