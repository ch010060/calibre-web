#!/usr/bin/env python3
"""
Repack CBZ/ZIP archives so AVIF entries use ZIP STORE.

The script is designed for Calibre libraries:
- walk a library root recursively;
- rewrite only archives that contain compressed .avif entries;
- keep non-AVIF entries on their original ZIP compression method;
- write a same-directory temporary archive, verify it, then replace atomically;
- create a .bak sidecar backup by default.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path


ARCHIVE_EXTENSIONS = {".cbz", ".zip"}
SKIP_DIR_NAMES = {".caltrash", ".calnotes", "_plugin"}
AVIF_SUFFIX = ".avif"


@dataclass(frozen=True)
class ArchiveResult:
    path: str
    status: str
    entries: int = 0
    avif_entries: int = 0
    changed_entries: int = 0
    original_size: int = 0
    new_size: int = 0
    elapsed_sec: float = 0.0
    message: str = ""


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Repack CBZ/ZIP files so .avif entries use ZIP STORE instead of DEFLATE.",
    )
    parser.add_argument("library_root", help="Calibre library root or a single .cbz/.zip file")
    parser.add_argument("--dry-run", action="store_true", help="scan and report without writing files")
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="replace archives without creating .bak files; use only after testing on a small sample",
    )
    parser.add_argument(
        "--backup-suffix",
        default=".bak",
        help="backup suffix used next to the original archive; default: .bak",
    )
    parser.add_argument(
        "--overwrite-backup",
        action="store_true",
        help="allow replacing an existing backup file",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="parallel archive workers; default: 1 to avoid saturating external disks",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="print each changed/skipped archive",
    )
    return parser.parse_args(argv)


def is_archive(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in ARCHIVE_EXTENSIONS


def iter_archives(root: Path) -> list[Path]:
    if is_archive(root):
        return [root]
    archives: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES]
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.suffix.lower() in ARCHIVE_EXTENSIONS:
                archives.append(path)
    archives.sort(key=lambda p: str(p))
    return archives


def clone_zip_info(info: zipfile.ZipInfo, compression: int) -> zipfile.ZipInfo:
    new_info = zipfile.ZipInfo(info.filename, info.date_time)
    new_info.compress_type = compression
    new_info.comment = info.comment
    new_info.extra = info.extra
    new_info.internal_attr = info.internal_attr
    new_info.external_attr = info.external_attr
    new_info.create_system = info.create_system
    new_info.create_version = info.create_version
    new_info.extract_version = info.extract_version
    new_info.flag_bits = info.flag_bits & ~0x08
    new_info.volume = info.volume
    return new_info


def should_store_avif(info: zipfile.ZipInfo) -> bool:
    return (
        not info.is_dir()
        and info.filename.lower().endswith(AVIF_SUFFIX)
        and info.compress_type != zipfile.ZIP_STORED
    )


def inspect_archive(path: Path) -> tuple[int, int, int]:
    with zipfile.ZipFile(path, "r") as zf:
        infos = zf.infolist()
        avif_entries = sum(
            1 for info in infos if not info.is_dir() and info.filename.lower().endswith(AVIF_SUFFIX)
        )
        changed_entries = sum(1 for info in infos if should_store_avif(info))
        return len(infos), avif_entries, changed_entries


def verify_repacked_archive(path: Path) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member:
            raise RuntimeError(f"verification failed at member: {bad_member}")
        for info in zf.infolist():
            if should_store_avif(info):
                raise RuntimeError(f"AVIF member is still compressed: {info.filename}")


def repack_archive(
    path_text: str,
    dry_run: bool,
    no_backup: bool,
    backup_suffix: str,
    overwrite_backup: bool,
) -> ArchiveResult:
    start = time.time()
    path = Path(path_text)
    tmp_path: Path | None = None
    try:
        original_size = path.stat().st_size
        entries, avif_entries, changed_entries = inspect_archive(path)
        if changed_entries == 0:
            return ArchiveResult(
                path=str(path),
                status="already_ok",
                entries=entries,
                avif_entries=avif_entries,
                original_size=original_size,
                new_size=original_size,
                elapsed_sec=time.time() - start,
            )
        if dry_run:
            return ArchiveResult(
                path=str(path),
                status="would_repack",
                entries=entries,
                avif_entries=avif_entries,
                changed_entries=changed_entries,
                original_size=original_size,
                new_size=original_size,
                elapsed_sec=time.time() - start,
            )

        backup_path = Path(str(path) + backup_suffix)
        if not no_backup and backup_path.exists() and not overwrite_backup:
            return ArchiveResult(
                path=str(path),
                status="error",
                entries=entries,
                avif_entries=avif_entries,
                changed_entries=changed_entries,
                original_size=original_size,
                elapsed_sec=time.time() - start,
                message=f"backup exists: {backup_path}",
            )

        with tempfile.NamedTemporaryFile(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)

        with zipfile.ZipFile(path, "r") as source, zipfile.ZipFile(
            tmp_path,
            "w",
            allowZip64=True,
        ) as target:
            target.comment = source.comment
            for info in source.infolist():
                if info.flag_bits & 0x01:
                    raise RuntimeError(f"encrypted ZIP member is unsupported: {info.filename}")
                data = source.read(info.filename)
                compression = zipfile.ZIP_STORED if should_store_avif(info) else info.compress_type
                target.writestr(clone_zip_info(info, compression), data)

        verify_repacked_archive(tmp_path)
        new_size = tmp_path.stat().st_size

        if not no_backup:
            if backup_path.exists() and overwrite_backup:
                backup_path.unlink()
            os.replace(path, backup_path)
            os.replace(tmp_path, path)
        else:
            os.replace(tmp_path, path)

        return ArchiveResult(
            path=str(path),
            status="repacked",
            entries=entries,
            avif_entries=avif_entries,
            changed_entries=changed_entries,
            original_size=original_size,
            new_size=new_size,
            elapsed_sec=time.time() - start,
        )
    except Exception as exc:  # noqa: BLE001 - CLI must continue across a large library.
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return ArchiveResult(
            path=str(path),
            status="error",
            elapsed_sec=time.time() - start,
            message=str(exc),
        )


def summarize(results: list[ArchiveResult]) -> str:
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    original = sum(result.original_size for result in results)
    new = sum(result.new_size or result.original_size for result in results)
    delta = new - original
    parts = [
        f"total={len(results)}",
        f"repacked={counts.get('repacked', 0)}",
        f"would_repack={counts.get('would_repack', 0)}",
        f"already_ok={counts.get('already_ok', 0)}",
        f"error={counts.get('error', 0)}",
        f"size_delta_bytes={delta}",
    ]
    return "SUMMARY " + " ".join(parts)


def print_result(result: ArchiveResult) -> None:
    base = (
        f"{result.status} entries={result.entries} avif={result.avif_entries} "
        f"changed={result.changed_entries} size={result.original_size}->{result.new_size} "
        f"elapsed={result.elapsed_sec:.2f}s {result.path}"
    )
    if result.message:
        base += f" :: {result.message}"
    print(base, flush=True)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    root = Path(args.library_root).expanduser()
    if not root.exists():
        print(f"ERROR path does not exist: {root}", file=sys.stderr)
        return 2
    if args.workers < 1:
        print("ERROR --workers must be >= 1", file=sys.stderr)
        return 2

    archives = iter_archives(root)
    if not archives:
        print(f"SUMMARY total=0 repacked=0 would_repack=0 already_ok=0 error=0 size_delta_bytes=0")
        return 0

    results: list[ArchiveResult] = []
    if args.workers == 1:
        for archive in archives:
            result = repack_archive(
                str(archive),
                args.dry_run,
                args.no_backup,
                args.backup_suffix,
                args.overwrite_backup,
            )
            results.append(result)
            if args.verbose or result.status in {"repacked", "would_repack", "error"}:
                print_result(result)
    else:
        with ProcessPoolExecutor(max_workers=args.workers) as executor:
            futures = [
                executor.submit(
                    repack_archive,
                    str(archive),
                    args.dry_run,
                    args.no_backup,
                    args.backup_suffix,
                    args.overwrite_backup,
                )
                for archive in archives
            ]
            for future in as_completed(futures):
                result = future.result()
                results.append(result)
                if args.verbose or result.status in {"repacked", "would_repack", "error"}:
                    print_result(result)

    print(summarize(results), flush=True)
    return 1 if any(result.status == "error" for result in results) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
