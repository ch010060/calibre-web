"""Preview local tag proposals. Only --apply NEW_PRIVATE_DIRECTORY writes app.db."""
import argparse
from collections import defaultdict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from unicodedata import normalize
import uuid


COLUMNS = "book_id,book_uuid,tag_id,tag_name,tag_key,state,version,promoted_by"


def _key(name):
    # Same identity as ub._ai_tag_key, including the namespace.
    return normalize("NFKC", name).strip().casefold()


def _open(path, mode="ro"):
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def _proposals(db, root, plan, stats):
    catalog = dict(db.execute("SELECT id,name FROM library.tags"))
    manual = defaultdict(set)
    for book, name in db.execute(
            "SELECT l.book,t.name FROM library.books_tags_link l JOIN library.tags t ON t.id=l.tag"):
        manual[book].add(name)
    existing, stale = set(), set()
    for book, uid, tag, name, key in db.execute("SELECT book_id,book_uuid,tag_id,tag_name,tag_key FROM main.ai_tag"):
        target = existing if catalog.get(tag) == name and key == _key(name) else stale
        target.update(((book, uid, tag), (book, uid, key)))
    rows, sources = [], {}
    with Path(plan).open(encoding="utf-8") as file:
        for line in file:
            item = json.loads(line)
            book, uid = item["book_id"], item["book_uuid"]
            if (type(book) is not int or book <= 0 or book in sources or not isinstance(uid, str)
                    or not uid.strip() or not isinstance(item["tags"], list)
                    or any(type(item[k]) is not int for k in ("mt", "size"))):
                raise ValueError("Invalid or duplicate book")
            result = db.execute(
                "SELECT b.uuid,b.path,d.name FROM library.books b JOIN library.data d ON d.book=b.id "
                "WHERE b.id=? AND d.format='CBZ'", (book,)).fetchall()
            if len(result) != 1 or result[0][0] != uid:
                raise ValueError(f"Missing or replaced book {book}")
            _, directory, name = result[0]
            path = root / directory / (name + ".cbz")
            if path.resolve(strict=True) != path or not path.is_relative_to(root) or not path.is_file():
                raise ValueError(f"Invalid archive path for book {book}")
            expected = {"st_mtime_ns": item["mt"], "st_size": item["size"]}
            for field, attr in (("ctime", "st_ctime_ns"), ("inode", "st_ino")):
                if field in item:
                    expected[attr] = item[field]
            sources[book] = (path, expected)
            if item.get("manual") != sorted(manual[book]):
                raise ValueError(f"Manual tags changed for book {book}, regenerate the plan")
            manual_keys = {_key(t) for t in manual[book]}
            seen = set()
            for entry in item["tags"]:
                tag, name, state = entry["tag_id"], entry["tag_name"], entry["state"]
                if (type(tag) is not int or tag <= 0 or not isinstance(name, str)
                        or catalog.get(tag) != name or state not in ("pending", "accepted")):
                    raise ValueError(f"Invalid or stale proposal for book {book}")
                key = _key(name)
                if not key or key in seen:
                    raise ValueError(f"Empty or duplicate label for book {book}")
                seen.add(key)
                stats["candidates"] += 1
                if key in manual_keys:
                    stats["manual"] += 1
                elif (book, uid, tag) in stale or (book, uid, key) in stale:
                    raise ValueError(f"Stale AI tag conflict for book {book}, tag {tag}")
                elif (book, uid, tag) in existing or (book, uid, key) in existing:
                    stats["existing"] += 1
                else:
                    rows.append((book, uid, tag, name, key, state, uuid.uuid4().hex, None))
    stats["books"] = len(sources)
    return rows, sources


def _check_sources(sources):
    for book, (path, expected) in sources.items():
        st = path.stat()
        if any(getattr(st, k) != v for k, v in expected.items()):
            raise ValueError(f"Archive changed for book {book}")


def _digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _backup(folder, app, library, rows, operation):
    # Reserve the writer lock before taking the snapshot. A separate reader
    # sees the exact pre-batch state without backing up a write transaction.
    folder.mkdir(mode=0o700)
    backup = folder / "app.db"
    with closing(_open(app)) as src, closing(sqlite3.connect(backup)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Backup integrity check failed")
    receipt = dict(app=str(app), library=str(library), operation=operation, rows=rows, backup=_digest(backup))
    data = json.dumps(receipt, ensure_ascii=False).encode()
    for name, content in (("receipt.json", data), ("receipt.sha256", hashlib.sha256(data).hexdigest().encode())):
        with (folder / name).open("xb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())


def _undo_rows(db, app, library, folder, stats):
    data = (folder / "receipt.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != (folder / "receipt.sha256").read_text(encoding="ascii"):
        raise ValueError("Damaged batch receipt")
    receipt = json.loads(data)
    if (receipt["operation"] != "insert" or (receipt["app"], receipt["library"]) != (str(app), str(library))
            or receipt["backup"] != _digest(folder / "app.db")):
        raise ValueError("Wrong target or damaged backup")
    before = receipt["rows"]
    current = set(db.execute(f"SELECT {COLUMNS} FROM main.ai_tag WHERE promoted_by IS NULL "
                             "AND state IN ('pending','accepted')"))
    rows = [tuple(row) for row in before if tuple(row) in current]
    stats.update(books=len({r[0] for r in before}), candidates=len(before), preserved=len(before) - len(rows))
    return rows


def stage_batch(app, library, *, plan=None, undo=None, apply=None):
    """Apply a JSONL export or undo its unchanged inserts. No server imports or migrations."""
    if (plan is None) == (undo is None):
        raise ValueError("Supply either a plan or an undo directory")
    app, library = Path(app).resolve(strict=True), Path(library).resolve(strict=True)
    if app.samefile(library):
        raise ValueError("The application and library must be separate databases")
    stats = dict(books=0, candidates=0, manual=0, existing=0, changes=0, preserved=0, applied=False)
    with closing(_open(app, "rw" if apply else "ro")) as db, closing(_open(library)) as monitor, db:
        db.execute("ATTACH DATABASE ? AS library", (library.as_uri() + "?mode=ro",))
        revision = monitor.execute("PRAGMA data_version").fetchone()
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        if plan is not None:
            rows, sources = _proposals(db, library.parent, plan, stats)
            _check_sources(sources)
        else:
            rows = _undo_rows(db, app, library, Path(undo), stats)
            sources = {}
        stats["changes"] = len(rows)
        if apply and rows:
            _backup(Path(apply), app, library, rows, "insert" if plan is not None else "undo")
            if plan is not None:
                sql = f"INSERT INTO main.ai_tag ({COLUMNS}) VALUES (?,?,?,?,?,?,?,?)"
            else:
                sql = "DELETE FROM main.ai_tag WHERE " + " AND ".join(c + " IS ?" for c in COLUMNS.split(","))
            if db.executemany(sql, rows).rowcount != len(rows):
                raise ValueError("Batch row count mismatch")
            _check_sources(sources)
            stats["applied"] = True
        if revision != monitor.execute("PRAGMA data_version").fetchone():
            raise ValueError("Library changed during validation")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, help="Existing Calibre-Web app.db")
    parser.add_argument("--library", required=True, help="Read-only calibre metadata.db")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", dest="plan", help="JSONL proposals")
    source.add_argument("--undo", help="Original batch backup directory")
    parser.add_argument("--apply", metavar="NEW_DIRECTORY", help="Back up and commit. Default is preview only")
    print(json.dumps(stage_batch(**vars(parser.parse_args())), sort_keys=True))


if __name__ == "__main__":
    main()
