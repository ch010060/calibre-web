"""Run exactly one failed daily step using its existing incremental policy."""
from pathlib import Path

from scripts.maintenance_events import PHASES, outcome
from .. import constants, meili_sync, ub
from ..database_maintenance import MaintenanceError
from ..services.worker import STAT_FINISH_SUCCESS
from . import thumbnail_coverage
from .thumbnail import TaskGenerateContentThumbnails, TaskGenerateCoverThumbnails


def _counts(values):
    return {key: value for key, value in values.items() if type(value) is int}


def _search(config, guard):
    if not (config.schedule_meilisearch_sync and config.config_meilisearch_enabled
            and config.config_meilisearch_host):
        raise MaintenanceError("disabled")
    result, plan = meili_sync.reconcile("scan")
    if not meili_sync.retry_safe(result):
        return "partial", dict(_counts(result), blocked=1)
    if not any(result[k] for k in ("missing", "changed", "vector_repairable", "aliases_changed", "aliases_recoverable")):
        return "unchanged", _counts(result)
    guard()
    # The plan binds the library, remote documents, alias delta and vector gaps.
    result, _ = meili_sync.reconcile("sync", approved=plan, retry_guard=guard)
    state = "partial" if result["vector_status"] in ("missing", "unavailable") else "ok"
    return state, _counts(result)


def _creator(phase, config, guard):
    from .. import creator_directory

    catalog = creator_directory.location()
    library = Path(config.config_calibre_dir).resolve(strict=True)
    edits = creator_directory.sidecar("edits")
    state = creator_directory.sidecar(phase.removeprefix("creator_"))
    if (not state.is_file() or state.is_symlink() or state.stat().st_nlink != 1 or not catalog.is_file()
            or not (library / "metadata.db").is_file() or state.resolve() == Path(ub.app_DB_path).resolve()):
        raise MaintenanceError("disabled")
    if phase == "creator_pixiv":
        from scripts.creator_pixiv import refresh_creator_pixiv
        report = refresh_creator_pixiv(catalog, library, edits, state, guard=guard)
    elif phase == "creator_discovery":
        from scripts.creator_maintenance import run_daily
        report = run_daily(catalog, library, edits, state, ub.app_DB_path, guard=guard, retry_only=True)
        counts = {f"{step}_{key}": value for step in ("discovery", "registration", "merges", "sources")
                  for key, value in _counts(report.get(step, {})).items()}
        return outcome(report), counts
    elif phase == "creator_banners":
        from scripts.creator_banners import build_creator_banners
        report = build_creator_banners(catalog, library, state, edits, cleanup=False, guard=guard)
    elif phase == "creator_backdrops":
        from scripts.creator_backdrops import build_creator_backdrops
        report = build_creator_backdrops(catalog, library, state, edits, creator_directory.sidecar("banners"),
                                         cleanup=False, guard=guard)
    else:
        raise MaintenanceError("invalid")
    return outcome(report), _counts(report)


def execute(phase, config, worker_thread, guard):
    """The caller owns authorization, the maintenance lease and foreground/pause checks."""
    if phase not in PHASES:
        raise MaintenanceError("invalid")
    if not config.schedule_auto_maintenance or config.config_use_google_drive:
        raise MaintenanceError("disabled")
    guard()
    if phase == "search":
        return _search(config, guard)
    if phase.startswith("creator_"):
        return _creator(phase, config, guard)
    if phase == "coverage":
        summary, _, _ = thumbnail_coverage.scan(ub.app_DB_path, config.config_calibre_dir, config.config_calibre_uuid,
                                                constants.CACHE_DIR, scheduled=True, guard=guard, retry_guard=guard)
        covers = config.schedule_generate_book_covers and (summary["missing_covers"] or summary["bad_sources"])
        pages = config.config_content_thumbs_enabled and (summary["missing_pages"] or summary["bad_archives"])
        return "partial" if covers or pages else "ok", _counts(summary)
    if phase == "covers" and config.schedule_generate_book_covers:
        child = TaskGenerateCoverThumbnails()
    elif phase == "pages" and config.config_content_thumbs_enabled:
        child = TaskGenerateContentThumbnails()
    else:
        raise MaintenanceError("disabled")
    # Let a guard interruption propagate to the enclosing task at a book boundary.
    child.run(worker_thread, guard=guard)
    counts = dict(generated=child.generated, reused=child.skipped, failed=child.failed)
    if child.stat != STAT_FINISH_SUCCESS:
        return "partial" if child.generated or child.skipped else "failed", counts
    return outcome(counts), counts
