"""Run opted-in local library maintenance in order on the existing worker."""
from datetime import datetime
from pathlib import Path

from scripts import intake_status, maintenance_events
from .. import constants, database_maintenance as dbm, household, meili_sync, search_warmup, snapshots, task_progress, ub
from ..cache_maintenance import _ReadCache, maintain_cache
from ..services.worker import CalibreTask, STAT_ENDED, STAT_CANCELLED, STAT_FINISH_SUCCESS
from . import catalog_changes, intake, maintenance_history, thumbnail_coverage
from .database import TaskReconnectDatabase
from .thumbnail import TaskGenerateCoverThumbnails, TaskGenerateContentThumbnails, TaskGenerateSeriesThumbnails


def dashboard_history(settings):
    return maintenance_history.history(ub.app_DB_path, settings.config_calibre_uuid)


class DailyMaintenance(CalibreTask):
    latest = None

    def __init__(self, settings, reconnect=False):
        self._child = None
        super().__init__("")
        self.scheduled = True
        self.reconnect = reconnect
        self.settings = settings

    @property
    def name(self):
        return "Daily library maintenance"

    @property
    def is_cancellable(self):
        return self._child is not None and self._child.is_cancellable

    @CalibreTask.stat.setter
    def stat(self, value):
        self._stat = value
        child = self._child
        if child is not None and value in (STAT_ENDED, STAT_CANCELLED):
            child.stat = value

    def _paths(self):
        return ub.app_DB_path, self.settings.config_calibre_dir, self.settings.config_calibre_uuid

    def run(self, worker_thread):
        journal = maintenance_events.Journal(ub.app_DB_path, self.settings.config_calibre_uuid, "daily")
        journal.begin("wait_lock")
        try:
            with intake_status.worker_lock(ub.app_DB_path):
                self._run_locked(worker_thread, journal)
        except BaseException as exc:
            if journal.row["state"] == "running":
                waiting = journal.row["steps"][-1]["name"] == "wait_lock"
                state = "deferred" if waiting and isinstance(exc, BlockingIOError) else "interrupted"
                journal.finish(state, {}, type(exc).__name__)
            raise

    def _run_locked(self, worker_thread, journal):
        cfg = self.settings
        paths = self._paths()
        report = dict(time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), errors=[])
        timing = maintenance_history.Run(paths[0], paths[2], report, journal)
        phase = "database"
        task_progress.phase(phase)
        try:
            if not cfg.schedule_auto_maintenance or cfg.config_use_google_drive:
                raise dbm.MaintenanceError("disabled")
            catalog = (Path(paths[1]) / "metadata.db").resolve(strict=True)
            stamp = dbm._catalog_stamp(catalog)

            def guard():
                if (not cfg.schedule_auto_maintenance or cfg.config_use_google_drive
                        or paths != self._paths() or stamp != dbm._catalog_stamp(catalog)):
                    raise dbm.MaintenanceError("changed")

            search = cfg.schedule_meilisearch_sync and cfg.config_meilisearch_enabled and cfg.config_meilisearch_host
            jobs = (
                (self.reconnect, "reconnect", TaskReconnectDatabase),
                (cfg.schedule_generate_book_covers, "covers", TaskGenerateCoverThumbnails),
                (cfg.config_content_thumbs_enabled, "pages", TaskGenerateContentThumbnails),
                (cfg.schedule_generate_series_covers, "series", TaskGenerateSeriesThumbnails),
            )
            self.planned = (["database"] + (["search"] if search else []) + ["cache"]
                            + [name for enabled, name, _ in jobs if enabled] + ["coverage", "retention"])
            data, _ = dbm.maintain(*paths, "daily")
            report.update(backup=data.get("backup"), rows=data["rows"], unknown=data.get("unknown", 0))
            for key in ("backup_status", "backup_snapshot", "backup_verified_at", "backup_previous_invalid"):
                if key in data:
                    report[key] = data[key]
            guard()
            from .. import access, passkeys
            household.prune(paths[0])
            access.prune(paths[0])
            passkeys.prune(paths[0])
            batch = None
            if data.get("books"):
                timing.begin("inventory")
                try:
                    batch = intake.Batch(*paths, _ReadCache(Path(constants.CACHE_DIR)))
                    report["inventory"] = len(batch.items)
                except Exception as exc:
                    report["errors"].append("intake/" + type(exc).__name__)
            options = {"intake": batch.items} if batch and batch.items else {}
            if search:
                phase = "search"
                timing.begin(phase)
                task_progress.phase(phase)
                guard()
                try:
                    _, plan = meili_sync.reconcile("scan")
                    guard()
                    result, _ = meili_sync.reconcile("sync", approved=plan, **options)
                    report.update(index=result["removed"], uploaded=result["uploaded"])
                    for field in ("library", "embedded", "vector_missing", "vector_status", "repaired",
                                  "aliases_changed", "aliases_updated", "aliases_recoverable"):
                        if field in result:
                            report[field] = result[field]
                    report["unknown"] += result["unknown"]
                    if result.get("vector_status") in ("missing", "unavailable"):
                        report["errors"].append("search/vectors")
                        task_progress.phase(phase, state="partial")
                except (dbm.MaintenanceError, OSError) as exc:
                    # A search outage must not block independent cache maintenance.
                    reason = str(exc) if isinstance(exc, dbm.MaintenanceError) else "offline"
                    report["errors"].append("search/" + reason)
                    task_progress.phase(phase, state="failed")
            phase = "cache"
            timing.begin(phase)
            task_progress.phase(phase)
            guard()
            cache = constants.CACHE_DIR
            result, plan = maintain_cache(*paths, cache, scheduled=True)
            if plan:
                guard()
                result, _ = maintain_cache(*paths, cache, approved=plan)
            report["files"] = result.get("removed", 0)
            report["unknown"] += result["unknown"]
            for enabled, phase, factory in jobs:
                if not enabled:
                    continue
                timing.begin(phase)
                task_progress.phase(phase)
                guard()
                self.message = phase
                child = factory()
                if phase == "pages" and batch:
                    child.intake = batch.items
                    child.intake_checkpoint = batch.checkpoint
                self._child = child
                try:
                    child.start(worker_thread)
                finally:
                    self._child = None
                if self.stat in (STAT_ENDED, STAT_CANCELLED):
                    report["errors"].append(phase + "/stopped")
                    task_progress.phase(phase, state="stopped")
                    DailyMaintenance.latest = report
                    timing.finish()
                    return
                if child.stat != STAT_FINISH_SUCCESS:
                    report["errors"].append(phase + "/failed")
                    processed = getattr(child, "generated", 0) or getattr(child, "skipped", 0)
                    task_progress.phase(phase, state="partial" if processed else "failed")
                if hasattr(child, "generated"):
                    report[phase] = child.generated
                    timing.metrics[phase] = dict(generated=child.generated, reused=getattr(child, "skipped", 0),
                                                 failed=getattr(child, "failed", 0))
            phase = "coverage"
            self.message = phase
            timing.begin(phase)
            task_progress.phase(phase)
            try:
                summary, _, _ = thumbnail_coverage.scan(*paths, cache, scheduled=True, guard=guard, **options)
                report[phase] = summary
                task_progress.report(phase, **{key: summary[key] for key in thumbnail_coverage.FIELDS})
                # Report both totals, but intentionally disabled generators cannot fail the daily run.
                covers = cfg.schedule_generate_book_covers
                pages = cfg.config_content_thumbs_enabled
                missing = (covers and summary["missing_covers"]) or (pages and summary["missing_pages"])
                broken = (covers and summary["bad_sources"]) or (pages and summary["bad_archives"])
                if missing:
                    report["errors"].append("coverage/missing")
                if broken:
                    report["errors"].append("coverage/source")
                if missing or broken:
                    task_progress.phase(phase, state="partial")
            except Exception as exc:
                changed = isinstance(exc, dbm.MaintenanceError) and str(exc) == "changed"
                report["errors"].append("coverage/changed" if changed else "coverage/failed")
                task_progress.report(phase)
                task_progress.phase(phase, state="failed")
            if batch:
                phase = "intake"
                timing.begin(phase)
                for row in batch.items.values():
                    if not search:
                        row.update(index="disabled", vector="disabled")
                    if not cfg.config_content_thumbs_enabled and row["check_archive"]:
                        row["archive"] = "disabled"
                report["intake"] = batch.finish(guard)
            if not report["errors"]:
                phase = "retention"
                timing.begin(phase)
                task_progress.phase(phase)
                guard()
                retention = snapshots.prune(paths[0], paths[2])
                report["retired"] = retention["removed"]
                if retention.get("skipped"):
                    timing.metrics[phase] = {"skipped": True}
                    task_progress.phase(phase, state="skipped")
            else:
                task_progress.phase("retention", state="skipped")
            if search and getattr(cfg, "ai_search_enabled", False):
                search_warmup.warm_async()
            if all(error.startswith("search/") for error in report["errors"]):
                from .. import creator_directory
                state = (creator_directory.sidecar('discovery')
                         if getattr(creator_directory.cli_param, 'settings_path', None) else None)

                def paused_by_admin():
                    reason = maintenance_events.pause_reason(paths[0], paths[2])
                    if reason:
                        report["creator_paused"] = reason
                    return reason

                def allow_artwork():
                    if not state or report["errors"]:
                        return False
                    paused = paused_by_admin() or intake_status.foreground() or report.get("creator_discovery", {}).get(
                        "sources", {}).get("paused")
                    if paused:
                        report["creator_paused"] = paused
                    return "creator_paused" not in report

                regenerate = ()
                if state and state.is_file() and not state.is_symlink():
                    try:
                        from scripts.creator_maintenance import artwork_requests
                        regenerate = artwork_requests(state)
                    except Exception as exc:
                        report['creator_requests'] = {'error': type(exc).__name__}
                if allow_artwork() and creator_directory.sidecar('pixiv').is_file():
                    phase = "creator_pixiv"
                    timing.begin(phase)
                    guard()
                    try:
                        from scripts.creator_pixiv import refresh_creator_pixiv
                        report[phase] = refresh_creator_pixiv(
                            creator_directory.location(), catalog.parent, creator_directory.sidecar('edits'),
                            creator_directory.sidecar('pixiv'), guard=guard, pause=paused_by_admin)
                    except dbm.MaintenanceError:
                        raise
                    except Exception as exc:
                        # An optional remote source must not prevent local artwork or history updates.
                        report[phase] = {"error": type(exc).__name__}
                if state and state.is_file() and not state.is_symlink() and not paused_by_admin():
                    phase = 'creator_discovery'
                    timing.begin(phase)
                    guard()
                    try:
                        from scripts.creator_maintenance import run_daily
                        report[phase] = run_daily(creator_directory.location(), catalog.parent,
                                                  creator_directory.sidecar('edits'), state, paths[0], guard=guard,
                                                  pause=paused_by_admin)
                    except dbm.MaintenanceError:
                        raise
                    except Exception as exc:
                        report[phase] = {'error': type(exc).__name__}
                    guard()
                class ArtworkPaused(Exception):
                    pass

                def artwork_guard():
                    guard()
                    if paused_by_admin():
                        raise ArtworkPaused

                def render(builder, *args, keys):
                    timing.begin(phase)
                    try:
                        artwork_guard()
                        summary = builder(creator_directory.location(), catalog.parent, *args,
                                          regenerate=keys, guard=artwork_guard)
                    except ArtworkPaused:
                        timing.metrics[phase] = {"paused": True}
                        return
                    timing.metrics[phase] = summary
                    report[phase] = summary['written']

                if allow_artwork() and creator_directory.sidecar('banners').is_file():
                    phase = "creator_banners"
                    from scripts.creator_banners import build_creator_banners
                    from scripts.creator_maintenance import pending_banners
                    pending = pending_banners(state, regenerate)
                    render(build_creator_banners, creator_directory.sidecar('banners'),
                           creator_directory.sidecar('edits'), keys=pending)
                    if pending and phase in report:
                        guard()
                        artwork_requests(state, banners_done=pending)
                # A manual refresh is acknowledged only after both assets have been written.
                if ((regenerate and 'creator_banners' in report and not paused_by_admin() or allow_artwork())
                        and creator_directory.sidecar('backdrops').is_file()):
                    phase = "creator_backdrops"
                    from scripts.creator_backdrops import build_creator_backdrops
                    render(build_creator_backdrops, creator_directory.sidecar('backdrops'),
                           creator_directory.sidecar('edits'), creator_directory.sidecar('banners'), keys=regenerate)
                if regenerate and 'creator_banners' in report and 'creator_backdrops' in report:
                    guard()
                    artwork_requests(state, completed=regenerate)
            if batch:
                from .. import creator_directory
                phase = "processing"
                timing.begin(phase)
                guard()
                report[phase] = batch.processing(creator_directory, guard)
                if getattr(creator_directory.cli_param, 'settings_path', None):
                    from .. import creator_follows
                    phase = 'creator_inbox'
                    timing.begin(phase)
                    try:
                        report[phase] = creator_follows.refresh(batch.processed_store, guard)
                    except dbm.MaintenanceError:
                        raise
                    except Exception as exc:
                        report[phase] = dict(failed=1, error=type(exc).__name__)
                    guard()
                if search and getattr(cfg, 'ai_search_enabled', False) and not report['errors']:
                    from .gallery_discovery import refresh_gallery
                    phase = 'gallery'
                    timing.begin(phase)
                    guard()
                    try:
                        report[phase] = refresh_gallery(cfg, guard=guard)
                    except Exception as exc:
                        # Discovery has a persistent retry marker. Preserve the successful catalog pass.
                        report[phase] = dict(failed=1, error=type(exc).__name__)
                    guard()
        except Exception as exc:
            reason = str(exc) if isinstance(exc, dbm.MaintenanceError) else type(exc).__name__
            if phase == "database" and "rows" not in report:
                report["backup_status"] = "skipped" if reason == "disabled" else "failed"
            report["errors"].append(phase + "/" + reason)
            task_progress.phase(phase, state="failed")
        if not report["errors"]:
            if batch or "creator_discovery" in report:
                timing.begin("catalog")
            catalog_changes.record(paths[0], paths[2], catalog, report)
        DailyMaintenance.latest = report
        timing.finish()
        self.message = ", ".join(f"{key}={value}" for key, value in report.items()
                                 if key not in ("errors", "coverage", "catalog_changes", "disk_free", "processing")
                                 and not key.startswith("backup_"))
        if report["errors"]:
            if "rows" in report:  # The database pass completed before a later failure.
                task_progress.partial()
            self._handleError(", ".join(report["errors"]))
        else:
            self._handleSuccess()
