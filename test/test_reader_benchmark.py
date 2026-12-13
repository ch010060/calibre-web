"""Regression tests for the isolated reader probe and its reported units."""
import importlib.util
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SPEC = importlib.util.spec_from_file_location("reader_benchmark", SCRIPTS / "reader_benchmark.py")
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)
CHROME = next((p for p in ("google-chrome", "chromium",
                           "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
               if shutil.which(p)), None)


class ReaderBenchmarkTest(unittest.TestCase):
    def test_cold_route_never_revisits_a_spread(self):
        route = probe.cold_targets(7, 6, 42)
        self.assertEqual(sorted(route), [("cold", i) for i in range(1, 7)])
        self.assertEqual(route, probe.cold_targets(7, 6, 42))
        for invalid in (0, 7):
            with self.assertRaises(ValueError):
                probe.cold_targets(7, invalid, 42)

    @unittest.skipUnless(shutil.which("node"), "Browser callback simulation requires Node.js")
    def test_same_frame_commit_timing_and_blank_bitmaps(self):
        script = """
const assert = require('node:assert/strict');
const window = globalThis, settings = {pageDisplay: 2}, totalImages = 4;
let tick, observer, requestAnimationFrame, pageSlots;
const performance = {now: () => tick};
const getComputedStyle = () => ({visibility: 'visible'});
const MutationObserver = class {
    constructor(cb) { observer = cb; }
    observe() {}
};
const __kthoomRenderStats = window.__kthoomRenderStats = {};
let click, current;
const ctx = {
    clearRect() {},
    drawImage(c) { current = c; },
    getImageData() { return {data: current.pixels}; }
};
const document = {
    createElement: () => ({getContext: () => ctx}),
    querySelector: () => ({click}),
    querySelectorAll: () => __kthoomRenderStats.displayed.map(i => pageSlots[i])
};
""" + probe.WATCH + """
const turn = """ + probe.TURN + """;
async function run(late, empty, solid = false) {
    tick = 0;
    probe.synthetic = true;
    const queue = [];
    requestAnimationFrame = f => queue.push(f);
    pageSlots = [0, 1, 2, 3].map(i => ({
        width: 80, height: 80, offsetWidth: 80, offsetHeight: 80,
        __kthoomRender: {pageIndex: i},
        pixels: i >= 4 - empty ? [255, 255, 255, solid ? 255 : 0] : [0, 0, 0, 255, 255, 255, 255, 255]
    }));
    __kthoomRenderStats.displayed = [0, 1];
    const commit = () => {
        Object.assign(__kthoomRenderStats, {committedPage: 2, commits: probe.commits + 1, displayed: [2, 3]});
        observer();
    };
    click = () => { if (!late) requestAnimationFrame(commit); };
    const result = turn(2, true);
    if (late) requestAnimationFrame(commit);
    for (tick = 16; tick <= 80; tick += 16) {
        for (const callback of queue.splice(0)) {
            callback();
            await Promise.resolve();
        }
    }
    assert.equal(probe.onCommit, null);
    return result;
}
(async () => {
    assert.equal((await run(false, 0)).elapsed, 16);
    assert.equal((await run(true, 0)).elapsed, 16);
    assert.equal((await run(true, 1)).partial, 3);
    assert.equal((await run(false, 2)).blank, 3);
    assert.equal((await run(false, 2, true)).blank, 3);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_nearest_rank_percentiles(self):
        self.assertEqual(probe.percentiles(list(range(100, 0, -1))),
                         {"n": 100, "p50": 50, "p95": 95, "p99": 99})
        self.assertEqual(probe.percentiles([42])["p99"], 42)
        self.assertIsNone(probe.percentiles([])["p50"])

    def test_wrap_and_random_are_not_sequential_turns(self):
        route = list(probe.targets(3, 5, 10, 33))
        self.assertEqual(route[:7], [
            ("sequential", 1), ("sequential", 2), ("wrap", 0),
            ("sequential", 1), ("sequential", 2), ("wrap", 0), ("sequential", 1),
        ])
        self.assertEqual(route, list(probe.targets(3, 5, 10, 33)))
        self.assertEqual(sum(kind == "random" for kind, _ in route), 10)
        self.assertTrue(all(a != b for (_, a), (_, b) in zip(route, route[1:])))
        with self.assertRaises(ValueError):
            list(probe.targets(1, 1, 0, 33))

    @unittest.skipUnless(all(importlib.util.find_spec(m) for m in ("PIL", "numpy", "scipy")),
                         "Optional screenshot metrics require Pillow, NumPy and SciPy")
    def test_full_reference_metrics(self):
        from PIL import Image

        image = Image.new("L", (257, 221), color=0)
        same = probe.quality(image, image)
        self.assertTrue(same["identical_luma"])
        self.assertIsNone(same["psnr_db"])
        self.assertEqual(same["scales"], 5)
        self.assertEqual(same["ssim"], 1)
        self.assertEqual(same["ms_ssim"], 1)
        other = image.copy()
        other.paste(255, (5, 10, 100, 120))
        changed = probe.quality(image, other)
        self.assertLess(changed["ssim"], 1)
        self.assertLess(changed["ms_ssim"], 1)
        self.assertGreater(changed["edge_mae"], 0)
        self.assertAlmostEqual(changed["psnr_db"], 7.352, delta=0.01)
        with self.assertRaises(ValueError):
            probe.quality(image, image.crop((0, 0, 100, 100)))

    @unittest.skipUnless(CHROME and importlib.util.find_spec("flask") and importlib.util.find_spec("PIL"),
                         "Integration test needs Chrome, Flask and Pillow")
    def test_isolated_spread(self):
        result = subprocess.run([
            sys.executable, str(SCRIPTS / "browser_cbz_perf_probe.py"), "--isolated",
            "--chrome", CHROME, "--viewport", "1024x640", "--spread", "--inspect-pixels",
            "--turns", "2", "--random-jumps", "2", "--opens", "2", "--dwell-ms", "10",
        ], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        data = json.loads(result.stdout)
        self.assertEqual(data["first_ms"]["n"], 2)
        self.assertEqual(data["turn_ms"]["sequential"]["n"], 2)
        self.assertEqual(data["turn_ms"]["random"]["n"], 2)
        self.assertEqual(data["samples"][-1]["turn"], 4)
        self.assertGreater(data["archive"]["bytes_completed"], 0)
        self.assertGreater(data["animation_frames"]["frames"], 0)
        self.assertEqual(data["failures"], 0)
