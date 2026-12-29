"""Run the same synthetic checks locally and on GitHub-hosted runners."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
QUICK = ("halftone_wasm zipstream_static search_aliases regression check_pr_actions "
         "local_tags_batch local_tags_policy local_tags_stage")
# Explicit suites keep optional hardware and live service probes out of CI.
PR = (
    "library_controls.LibraryRowTest "
    "search_rerank search_recall search_exact search_panel search_panel_ui search_suggestions "
    "search_visible_paging search_history search_breaker "
    "search_breaker_integration search_cache advanced_preferences language_badges "
    "reader_preferences page_favorites page_gallery spread_storage home_history library_progress reading_activity book_cleanup "
    "passkeys household pin_login pin_reauth pk_access view_settings "
    "personal_shelves personal_home shelf_center shelf_groups collections_view collections_ui shelf_home smart_filters "
    "database_maintenance snapshots snapshot_restore snapshot_admin snapshot_ui snapshot_filter "
    "metadata_backup meili_sync daily_snapshot task_monitor "
    "admin_health catalog_changes admin_dashboard search_breaker_admin maintenance_history "
    "reader_preferences_ui table_settings language_preferences search_webkit interface_image_cache_static pwa "
    "pwa_progress pwa_return pwa_insets pwa_app reader_end reader_completion "
    "reading_source reader_navigation reader_input reader_toolbar reader_device reader_lens reader_controls "
    "reader_next_prefetch reader_end_panel reader_continuity "
    "reader_rendering.ReaderRenderingTest.test_ipad_warms_only_the_next_large_spread_without_changing_the_cache_limit "
    "reader_rendering.ReaderRenderingTest.test_toc_opens_at_current_page_and_preserves_manual_scroll "
    "reader_rendering.ReaderRenderingTest.test_bad_thumbnail_does_not_starve_later_pages "
    "favorite_gallery_ui favorite_preview "
    "navigation_stability library_stability home_stability gallery_stability gallery_first_paint "
    "gallery_context gallery_tags gallery_hub gallery_scroll gallery_density gallery_layout book_stream ai_tags ai_advanced "
    "discovery_rank discovery_input discovery_endpoint gallery_discovery similar_books gallery_refresh "
    "creator_directory creator_follows creator_center_ui creator_banners creator_backdrops creator_composition creator_vision creator_pixiv unsigned_templates "
    "creator_discovery creator_sources creator_maintenance creator_merges creator_console creator_backup creator_restore "
    "archive_identity archive_check intake intake_search intake_processing intake_creators creator_registration "
    "intake_dashboard maintenance_events tag_telemetry maintenance_center maintenance_controls maintenance_retry "
    "nf_return nf_home nf_navigation nf5_library library_query external_library_changes "
    "comic_immersive.ComicImmersiveTest.test_gallery_requests_only_the_selected_versioned_cover_on_click "
    "cover_replacement.CoverReplacementTest archive_replacement.ArchiveReplacementTest"
)
# Keep native codec checks strict without requiring host libraries on the PR runner.
NATIVE = (
    "cover_replacement.WandCoverReplacementTest archive_replacement.AvifArchiveReplacementTest"
)


def run_tests(modules):
    sys.path[:0] = [str(ROOT), str(ROOT / "test")]
    suite = unittest.TestSuite()
    for name in modules.split():
        tests = unittest.defaultTestLoader.loadTestsFromName("test_" + name)
        if not tests.countTestCases():
            raise SystemExit(f"No tests found in test_{name}")
        suite.addTests(tests)
    result = unittest.TextTestRunner().run(suite)
    for test, reason in result.skipped:
        print(f"Required test skipped: {test} ({reason})", file=sys.stderr)
    if not result.wasSuccessful() or result.skipped or result.unexpectedSuccesses:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("quick", "pr", "native"))
    args = parser.parse_args()
    os.chdir(ROOT)
    with TemporaryDirectory() as temp:
        os.environ["CALIBRE_DBPATH"] = temp
        os.environ["PYTHONPYCACHEPREFIX"] = temp
        if args.stage == "quick":
            subprocess.run([sys.executable, "-m", "compileall", "-q", "cps.py", "cps", "scripts", "test"], check=True)
            for script in sorted(Path("cps/static/js").glob("*.js")):
                subprocess.run(["node", "--check", script], check=True)
            files = sorted(Path("test/js").glob("*.test.js"))
            if not files:
                raise SystemExit("No JavaScript tests found")
            subprocess.run(["node", "--test", *files], check=True)
            run_tests(QUICK)
        elif args.stage == "native":
            run_tests(NATIVE)
        else:
            # This module initializes the app's argument parser and has standalone assertions.
            subprocess.run([sys.executable, "test/test_content_thumbnail_task.py"], check=True)
            run_tests(PR)


if __name__ == "__main__":
    main()
