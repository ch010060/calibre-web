"""Verify and extract a snapshot to a new private directory, without a live database."""
import argparse
import os
import shutil
from pathlib import Path

from cps import snapshots
from cps.database_maintenance import MaintenanceError


def extract(app, library_uuid, label, destination):
    app = app.resolve()
    destination = destination.resolve()
    if destination.is_relative_to(app.parent / ".calibre-web-backups"):
        raise MaintenanceError("backup")
    with snapshots.lock:
        verified = snapshots.verify_pair(app, library_uuid, label)
        folder = snapshots.snapshot_folder(app, label)
        destination.mkdir(mode=0o700)
        for name, expected in verified["hashes"].items():
            source, target = folder / name, destination / name
            snapshots._regular(source)
            with source.open("rb") as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
                writer.flush()
                os.fsync(writer.fileno())
            target.chmod(0o600)
            if snapshots._sha(target) != expected:
                raise MaintenanceError("integrity")
    return sorted(verified["hashes"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path, help="App DB path beside the .calibre-web-backups directory")
    parser.add_argument("library_uuid")
    parser.add_argument("label")
    parser.add_argument("destination", type=Path)
    print("Verified:", ", ".join(extract(**vars(parser.parse_args()))))
