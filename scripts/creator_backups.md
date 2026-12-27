# Restoring creator data

Every new snapshot includes the active creator directory (v2 or legacy) and any existing edits, discovery and Pixiv databases alongside the application and library metadata. Manual images, decisions, merge records and edit history travel with their databases. Unchanged daily runs verify the previous generation. Changed runs keep a standalone set, using copy-on-write clones for eligible macOS files. The UI shows logical bytes, which can exceed physical disk usage.

Back up the original library files separately. Keep a private off-device copy of each complete snapshot directory, including `snapshot.json`. It contains sensitive account and creator data. Local snapshots alone cannot survive a volume failure.

## Normal recovery

Use the administrator database maintenance screen to preview a snapshot. Confirm the library, skipped books and included databases. Stop all other writers including scheduled jobs before confirming the restart. The server checks the preview again and saves a guard snapshot before publishing. On interrupted publication, startup attempts rollback to the guard and refuses to overwrite unrelated edits. If startup blocks, preserve the job and all database files for investigation.

## Missing database or different creator inventory

Automatic restore requires matching database roles. For disaster recovery, stop all writers and use the matching application version with a trusted snapshot. Set APP to the application database path next to `.calibre-web-backups` (the database may be missing), UUID to the library UUID, LABEL to the snapshot directory name and OUT to a **new** directory outside the backup tree. From the repository root run

```sh
python -m scripts.extract_snapshot "$APP" "$UUID" "$LABEL" "$OUT"
```

Only use the output after a successful exit. Compare the verified filenames to your configuration. Stage a fresh private installation and a separate copy of the original books. Put metadata.db with those books and the remaining databases beside the application database, respecting any creator path override. Never mix generations or reuse existing WAL or journal files. Raw extraction retains credentials, old paths and deleted-book references. Check paths and permissions in isolation before starting the server.

## Artwork

Generated banners and backdrops are excluded. Reuse matching caches or rebuild missing ones in staging. For a v2 installation with edits, set LIBRARY to the staged book directory and run

```sh
python -m scripts.creator_banners --catalog "$OUT/creators.v2.db" --library "$LIBRARY" --output "$OUT/creators.banners.db" --edits "$OUT/creators.edits.db"
python -m scripts.creator_backdrops --catalog "$OUT/creators.v2.db" --library "$LIBRARY" --output "$OUT/creators.backdrops.db" --edits "$OUT/creators.edits.db" --banners "$OUT/creators.banners.db"
```

Use the legacy filename where applicable and omit the edits argument if absent. Verify manual artwork, aliases, merge history and review decisions before resuming jobs.
