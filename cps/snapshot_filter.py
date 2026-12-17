"""Filter a disposable pair before offline publication. Never open the live book files."""
from contextlib import closing
from pathlib import Path
import re

from . import book_cleanup, constants, reauth_policy
from .database_maintenance import MaintenanceError, _connect, _verify


def filter_deleted(staged_app, staged_catalog, skipped, auto_maintenance=False):
    app, catalog = (Path(p).resolve(strict=True) for p in (staged_app, staged_catalog))
    if app.samefile(catalog) or any(type(key) is not int or key < 1 for key in skipped):
        raise MaintenanceError("invalid")
    with closing(_connect(app, write=True)) as db, db:
        db.execute("ATTACH DATABASE ? AS catalog", (catalog.as_uri() + "?mode=rw",))
        db.execute("BEGIN IMMEDIATE")
        original = {row[0] for row in db.execute("SELECT id FROM catalog.books")}
        if not original - skipped or not skipped <= original:
            raise MaintenanceError("empty")
        db.execute("CREATE TEMP TABLE omitted(id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO omitted VALUES (?)", ((key,) for key in skipped))
        if skipped:
            # Calibre's delete triggers handle its standard links and FTS tables.
            db.execute("DELETE FROM catalog.books WHERE id IN (SELECT id FROM temp.omitted)")
            tables = db.execute("SELECT name FROM catalog.sqlite_master WHERE type='table'").fetchall()
            for name, in tables:
                if not re.fullmatch(r"(?:books_\w+|custom_column_\d+|comments|conversion_options|data|"
                                    r"identifiers|last_read_positions|annotations|annotations_dirtied|metadata_dirtied)", name):
                    continue
                if any(col[1] == "book" for col in db.execute(f'PRAGMA catalog.table_info("{name}")')):
                    db.execute(f'DELETE FROM catalog."{name}" WHERE book IN (SELECT id FROM temp.omitted)')
            if {row[0] for row in db.execute("SELECT id FROM catalog.books")} != original - skipped:
                raise MaintenanceError("changed")

        tables = {row[0] for row in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
        # Older snapshots may predate several account tables. Remove pre-existing
        # dangling references too, including child rows before their parent.
        stale = "book_id > 0 AND book_id NOT IN (SELECT id FROM catalog.books)"
        if "kobo_reading_state" in tables:
            for table in tables.intersection(book_cleanup.KOBO_CHILDREN):
                db.execute(f"DELETE FROM main.{table} WHERE kobo_reading_state_id IN "
                           f"(SELECT id FROM main.kobo_reading_state WHERE {stale})")
        for table in tables.intersection(book_cleanup.BOOK_TABLES):
            db.execute(f"DELETE FROM main.{table} WHERE {stale}")
        if "thumbnail" in tables:
            db.execute("DELETE FROM main.thumbnail WHERE type=? AND entity_id NOT IN (SELECT id FROM catalog.books)",
                       (constants.THUMBNAIL_TYPE_COVER,))
        # Never revive a revoked passkey, PIN or session from a historical snapshot.
        for table in reauth_policy.CREDENTIAL_TABLES + ("remote_auth_token", "search_snapshot"):
            if table in tables:
                db.execute(f"DELETE FROM main.{table}")
        if "settings" in tables and not any(row[1] == "schedule_auto_maintenance"
                                            for row in db.execute("PRAGMA main.table_info(settings)")):
            db.execute("ALTER TABLE main.settings ADD COLUMN schedule_auto_maintenance BOOLEAN DEFAULT 0")
            db.execute("UPDATE main.settings SET schedule_auto_maintenance=?", (bool(auto_maintenance),))
        _verify(db)
        _verify(db, "catalog")
