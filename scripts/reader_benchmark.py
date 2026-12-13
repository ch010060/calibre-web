"""Reproducible CBZ reader benchmark. Use browser_cbz_perf_probe.py --isolated.

The probe starts a loopback-only Flask fixture with fake reading progress and
a clean headless browser. Flask and Pillow are required. Comparing screenshots
also needs NumPy and SciPy. Only use trusted local archives.

    python scripts/browser_cbz_perf_probe.py --isolated --viewport 1920x1080 \\
        --turns 500 --random-jumps 100 --dwell-ms 120 --archive sample.cbz
    python scripts/browser_cbz_perf_probe.py --isolated --spread --inspect-pixels
    python scripts/browser_cbz_perf_probe.py --isolated --shots review --quality-page 2

    python scripts/browser_cbz_perf_probe.py --isolated --cold-jumps 20 --archive sample.cbz

Cold jumps replace the usual route and disable prefetch. Each target is new
to the reader canvas cache. This does not flush OS or network caches. Chrome
runs headless with --disable-gpu, matching the live probe.
Timing ends at the DOM mutation microtask following a complete reader commit.
Pixel inspection flags fully transparent canvases. For synthetic pages it also
requires contrasting tones. Real pages can legitimately be all white/black. Wraps
are separate from sequential turns. Random jumps may hit the cache. Frame
sampling cannot prove a physical display never flashed. Pixel inspection adds
readback overhead, so run it separately from representative latency tests.
RSS and cumulative Chrome CPU are sampled every 25 turns, so short-lived
processes and memory spikes may be missed. Archive bytes count completed CDP
requests including headers. On/off quality scores indicate change, not gain.
Fixture CPU includes Python measurement overhead. The first opening starts
with a fresh profile. Further openings share the browser's HTTP cache.
"""
from __future__ import annotations

import base64
import io
import json
import math
import random
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path


def add_options(parser):
    parser.add_argument("--archive", type=Path, help="Local CBZ. Defaults to generated screen tones.")
    parser.add_argument("--opens", type=int, default=1, help="Initial navigation plus warm reloads.")
    parser.add_argument("--turns", type=int, default=32, help="Sequential turns, wrapping at the end.")
    parser.add_argument("--cold-jumps", type=int, help="Only visit distinct unread spreads without prefetch.")
    parser.add_argument("--random-jumps", type=int, default=24)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--dwell-ms", type=int, default=120, help="Pause between measurements.")
    parser.add_argument("--prefetch", type=int, default=5, choices=range(21))
    parser.add_argument("--spread", action="store_true", help="Measure two-page RTL spreads.")
    parser.add_argument("--inspect-pixels", action="store_true", help="Sample each canvas during turns.")
    parser.add_argument("--shots", type=Path, help="New directory for off/on PNGs and quality metrics.")
    parser.add_argument("--quality-page", type=int, default=1, help="First page of the capture, 1-based.")
    parser.add_argument("--reference", type=Path, help="Optional reference PNG at identical output size.")


def sample_archive():
    """Generate a small compressed fixture with enough distinct pages to evict old canvases."""
    from PIL import Image, ImageDraw

    source = Image.frombytes("L", (800, 1200), bytes(
        0 if x < 620 and (x // 2 + y // 2) % 2 else 255
        for y in range(1200) for x in range(800)
    ))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as book:
        for page in range(128):
            image = source.copy()
            paint = ImageDraw.Draw(image)
            y = 16 + 9 * page
            paint.rectangle((50, y, 750, y + 28), fill=255, outline=0, width=2)
            paint.text((630, y + 5), str(page + 1), fill=0)
            data = io.BytesIO()
            image.save(data, "PNG")
            book.writestr(f"{page:03}.png", data.getvalue())
    return archive.getvalue()


@contextmanager
def reader_server(archive):
    from flask import Flask, render_template, send_file
    from werkzeug.serving import make_server, WSGIRequestHandler

    class QuietHandler(WSGIRequestHandler):
        def log_request(self, *args, **kwargs):
            pass

    root = next(p / "cps" for p in Path(__file__).resolve().parents if (p / "cps/templates/readcbr.html").is_file())
    fixture = None if archive else sample_archive()
    app = Flask(__name__, static_folder=str(root / "static"), template_folder=str(root / "templates"))
    app.jinja_env.filters["shortentitle"] = str

    @app.get("/")
    def reader():
        def url(endpoint, **kwargs):
            return "/static/" + kwargs["filename"] if endpoint == "static" else "/" + endpoint

        return render_template(
            "readcbr.html", title="Benchmark", comicfile="1", extension="cbz", bookmark=None,
            g={"user": {"is_authenticated": False}}, url_for=url, _=str, csrf_token=lambda: "",
        ), {"Permissions-Policy": "fullscreen=()"}

    @app.get("/web.serve_book")
    def serve():
        return send_file(archive.resolve() if archive else io.BytesIO(fixture),
                         mimetype="application/zip", conditional=True)

    @app.post("/web.set_bookmark")
    @app.post("/web.toggle_read")
    def ignore():
        return "", 204

    with make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            thread.join()


def percentiles(samples):
    """Nearest rank. Small runs can have P95 and P99 equal to the maximum."""
    values = sorted(samples)
    result = {"n": len(values)}
    for p in (50, 95, 99):
        result[f"p{p}"] = round(values[math.ceil(len(values) * p / 100) - 1], 2) if values else None
    return result


def targets(groups, turns, jumps, seed):
    """Visit whole spreads. Count last-to-first seeks outside sequential timing."""
    if groups < 2 and (turns or jumps):
        raise ValueError("Need at least two distinct pages or spreads")
    position = 0
    for _ in range(turns):
        if position == groups - 1:
            position = 0
            yield "wrap", position
        position += 1
        yield "sequential", position
    rng = random.Random(seed)
    for _ in range(jumps):
        position = (position + rng.randrange(1, groups)) % groups
        yield "random", position


def cold_targets(groups, jumps, seed):
    if not 1 <= jumps < groups:
        raise ValueError(f"Cold jumps require 1 to {groups - 1} unread spreads")
    return [("cold", i) for i in random.Random(seed).sample(range(1, groups), jumps)]


def quality(reference, candidate):
    """Luma SSIM, MS-SSIM (valid 11 px Gaussian windows), PSNR and edge error."""
    import numpy as np
    from scipy.ndimage import gaussian_filter

    if reference.size != candidate.size or min(reference.size) < 11:
        raise ValueError("Quality images must have identical dimensions of at least 11 x 11")
    x, y = (np.asarray(img.convert("L"), dtype=np.float64) for img in (reference, candidate))
    mse = float(np.mean((x - y) ** 2))
    edge_mae = sum(float(np.mean(np.abs(np.diff(x, axis=i) - np.diff(y, axis=i)))) for i in (0, 1)) / 2

    def mean(a):
        return gaussian_filter(a, sigma=1.5, truncate=3.33)[5:-5, 5:-5]

    def halve(a):
        rows, cols = (n // 2 for n in a.shape)
        return a[:2 * rows, :2 * cols].reshape(rows, 2, cols, 2).mean(axis=(1, 3))

    weights = [0.0448, 0.2856, 0.3001, 0.2363, 0.1333]
    scores = []
    while min(x.shape) >= 11 and len(scores) < len(weights):
        a, b = mean(x), mean(y)
        contrast = (2 * (mean(x * y) - a * b) + 6.5025 * 9) / (
            mean(x * x) - a * a + mean(y * y) - b * b + 6.5025 * 9)
        similarity = (2 * a * b + 6.5025) / (a * a + b * b + 6.5025) * contrast
        scores.append((float(contrast.mean()), float(similarity.mean())))
        x, y = halve(x), halve(y)
    factors = [max(0, c) for c, _ in scores[:-1]] + [max(0, scores[-1][1])]
    weights = weights[:len(scores)]
    return {
        "ssim": scores[0][1], "scales": len(scores),
        "ms_ssim": math.prod(f ** (w / sum(weights)) for f, w in zip(factors, weights)),
        "psnr_db": 10 * math.log10(255 ** 2 / mse) if mse else None,
        "identical_luma": mse == 0, "edge_mae": edge_mae,
    }


# Begin observing before the reader initializes, including on very fast local loads.
WATCH = """
window.probe = {first: null, commits: 0, onCommit: null};
// A sampling rAF may run before the reader's rAF in the same frame. Record
// commits at the microtask checkpoint after canvas installation instead.
new MutationObserver(() => {
    const stats = window.__kthoomRenderStats;
    if (!stats?.commits || stats.commits === probe.commits) return;
    probe.commits = stats.commits;
    const now = performance.now();
    if (probe.first === null && stats.committedPage === 0) probe.first = now;
    if (probe.onCommit) probe.onCommit(stats.committedPage, now);
}).observe(document, {subtree: true, childList: true, attributes: true, attributeFilter: ["class"]});
"""

TURN = """
async (index, inspect) => {
    const expected = settings.pageDisplay === 2 && index % 2 === 0 && index + 1 < totalImages
        ? [index, index + 1] : [index];
    const before = __kthoomRenderStats.displayed;
    const scratch = inspect ? document.createElement("canvas") : null;
    if (inspect) scratch.width = scratch.height = 32;
    const ctx = inspect && scratch.getContext("2d", {willReadFrequently: true});
    const matches = (seen, goal) => goal.length === seen.length && goal.every((n, i) => n === seen[i]);
    const seen = new Map();
    function sample(canvas, id) {
        ctx.clearRect(0, 0, 32, 32);
        ctx.drawImage(canvas, 0, 0, 32, 32);
        const pixels = ctx.getImageData(0, 0, 32, 32).data;
        const old = seen.get(id);
        seen.set(id, pixels);
        let opaque = false, low = 255, high = 0;
        for (let j = 0; j < pixels.length; j += 4) {
            if (!pixels[j + 3]) continue;
            opaque = true;
            low = Math.min(low, pixels[j]);
            high = Math.max(high, pixels[j]);
        }
        return {
            empty: !opaque || (probe.synthetic && high - low < 32),
            changed: old && pixels.some((v, j) => old[j] !== v)
        };
    }
    if (inspect) before.forEach(i => sample(pageSlots[i], i));
    let frames = 0, blank = 0, partial = 0, changed = 0, elapsed = null, tail = 0;
    const start = performance.now();
    function observe() {
        const canvases = Array.from(document.querySelectorAll('.mainImage:not(.hide)'))
            .filter(c => c.offsetWidth && c.offsetHeight && getComputedStyle(c).visibility !== "hidden");
        const ids = canvases.map(c => c.width > 1 && c.height > 1 ? c.__kthoomRender?.pageIndex : -1);
        const samples = inspect ? canvases.map((canvas, i) => sample(canvas, ids[i])) : [];
        const invalid = ids.filter((id, i) => !(id >= 0) || samples[i]?.empty).length;
        if (invalid === ids.length) blank++;
        else if (invalid || (!matches(ids, expected) && (elapsed !== null || !matches(ids, before)))) partial++;
        if (samples.some(s => s.changed)) changed++;
        return matches(ids, expected);
    }
    probe.onCommit = (page, now) => {
        if (page !== index || elapsed !== null) return;
        elapsed = now - start;
        // Seed pixel comparison immediately, even if this frame's rAF
        // sampler already ran before the commit.
        if (inspect) {
            expected.forEach(i => sample(pageSlots[i], i));
        }
    };
    try {
        document.querySelector('#thumbnails a[data-page="' + (index + 1) + '"]').click();
        while (performance.now() - start < 15000) {
            await new Promise(resolve => requestAnimationFrame(resolve));
            frames++;
            if (observe() && elapsed !== null && (!inspect || ++tail >= 3))
                return {elapsed, frames, blank, partial, changed};
        }
    } finally {
        probe.onCommit = null;
    }
    throw new Error("Turn timed out at page " + (index + 1));
}
"""


def evaluate(client, js):
    value = client.call("Runtime.evaluate", {
        "expression": js, "awaitPromise": True, "returnByValue": True,
    }, timeout=20)
    if "exceptionDetails" in value:
        raise RuntimeError(value["exceptionDetails"].get("exception", {}).get("description", "Probe error"))
    return value["result"].get("value")


def capture_quality(client, args):
    """Use the same page, DPR and viewport for every input to the full-reference metrics."""
    from PIL import Image

    directory = args.shots
    directory.mkdir(parents=True, exist_ok=False)
    index = args.quality_page - 1
    target = index - index % 2 if args.spread else index
    if evaluate(client, "__kthoomRenderStats.committedPage") != target:
        evaluate(client, f"({TURN})({target}, false)")
    images = {}
    for name in ("off", "on"):
        enabled = json.dumps(name == "on")
        rect = evaluate(client, """
            (async (i, enabled) => {
                const commits = __kthoomRenderStats.commits;
                settings.descreen = enabled;
                updatePage();
                const start = performance.now();
                while (__kthoomRenderStats.commits === commits) {
                    if (performance.now() - start > 15000) throw new Error("Image update timed out");
                    await new Promise(resolve => requestAnimationFrame(resolve));
                }
                await new Promise(resolve => requestAnimationFrame(resolve));
                const c = pageSlots[i];
                const {x, y, width, height} = c.getBoundingClientRect();
                return {x, y, width, height, scale: 1};
            })
        """ + f"({index}, {enabled})")
        raw = base64.b64decode(client.call("Page.captureScreenshot", {"format": "png", "clip": rect})["data"])
        (directory / f"{name}.png").write_bytes(raw)
        images[name] = Image.open(io.BytesIO(raw))
    if args.reference:
        with Image.open(args.reference) as ref:
            return {name: quality(ref, image) for name, image in images.items()}
    return {"on_vs_off": quality(images["off"], images["on"])}


def cpu_snapshot(browser):
    return {p["id"]: p["cpuTime"] for p in browser.call("SystemInfo.getProcessInfo")["processInfo"]}


def benchmark(args, client, browser, memory):
    if args.opens < 1 or min(args.turns, args.random_jumps, args.dwell_ms) < 0:
        raise ValueError("Provide at least one open and non-negative counts and delays")
    if args.archive and not args.archive.is_file():
        raise ValueError("Local CBZ not found")
    if args.reference and not args.shots:
        raise ValueError("--reference requires --shots")
    cold = args.cold_jumps is not None
    settings = dict(direction=1, autoFullscreen=1, pageDisplay=2 if args.spread else 0,
                    prefetch=0 if cold else args.prefetch)
    bootstrap = f"localStorage.kthoomSettings = JSON.stringify({json.dumps(settings)});\n" + WATCH
    bootstrap += f"probe.synthetic = {json.dumps(not args.archive)};"
    client.call("Page.addScriptToEvaluateOnNewDocument", {"source": bootstrap})
    samples = []
    first = []
    timings = {"cold": []} if cold else {"sequential": [], "wrap": [], "random": []}
    failures = []
    network = dict(requests=0, bytes_completed=0, cancelled=0, failed=0)
    pending = set()
    cpu_seconds = 0

    def checkpoint(step):
        nonlocal previous, cpu_seconds
        processes = cpu_snapshot(browser)
        cpu_seconds += sum(max(0, v - previous.get(pid, 0)) for pid, v in processes.items())
        previous = processes
        perf = client.call("Performance.getMetrics")["metrics"]
        data = evaluate(client, """(() => {
            const {cacheBytes, cacheBudget, inFlightBytes, estimatedPeakBytes, prefetchWindow, prefetchUsed,
                workerFallbacks, filterFallbacks} = __kthoomRenderStats;
            return {cacheBytes, cacheBudget, inFlightBytes, estimatedPeakBytes, prefetchWindow, prefetchUsed,
                workerFallbacks, filterFallbacks};
        })()""")
        samples.append(dict(turn=step, rss_kib=memory().get("total_rss_kib"),
                            elapsed_s=round(time.monotonic() - start, 4),
                            fixture_cpu_seconds=round(time.process_time() - fixture_cpu, 4),
                            cpu_seconds=round(cpu_seconds, 4), reader=data,
                            js_heap_bytes=next((m["value"] for m in perf if m["name"] == "JSHeapUsedSize"), None)))
        for event in client.events:
            method, params = event.get("method"), event.get("params", {})
            key = params.get("requestId")
            if method == "Network.requestWillBeSent" and params["request"]["url"] == url + "web.serve_book":
                pending.add(key)
                network["requests"] += 1
            elif method == "Network.loadingFinished" and key in pending:
                network["bytes_completed"] += params["encodedDataLength"]
                pending.remove(key)
            elif method == "Network.loadingFailed" and key in pending:
                network["cancelled" if params.get("canceled") else "failed"] += 1
                pending.remove(key)
            elif method == "Runtime.exceptionThrown":
                failures.append({"turn": step, "exception": params["exceptionDetails"]["text"]})
        client.events.clear()

    with reader_server(args.archive) as url:
        previous = cpu_snapshot(browser)
        start, fixture_cpu = time.monotonic(), time.process_time()
        for iteration in range(args.opens):
            client.call("Page.navigate", {"url": url + "?run=" + str(iteration)})
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                state = evaluate(client, f"""location.search === '?run={iteration}' && window.probe?.first &&
                    [probe.first, totalImages, innerWidth, innerHeight, devicePixelRatio]""")
                if state:
                    break
                time.sleep(0.02)
            else:
                raise TimeoutError("First comic page did not render")
            first.append(state[0])
        _, count, width, height, dpr = state
        step = 2 if args.spread else 1
        if args.shots and not 1 <= args.quality_page <= count:
            raise ValueError("Requested screenshot is outside this book")
        checkpoint(0)
        frames = dict(frames=0, blank=0, partial=0, changed=0)
        groups = math.ceil(count / step)
        schedule = (cold_targets(groups, args.cold_jumps, args.seed) if cold
                    else targets(groups, args.turns, args.random_jumps, args.seed))
        i = 0
        for i, (kind, position) in enumerate(schedule, 1):
            index = position * step
            time.sleep(args.dwell_ms / 1000)
            result = evaluate(client, f"({TURN})({index}, {json.dumps(args.inspect_pixels)})")
            timings[kind].append(result["elapsed"])
            for k in frames:
                frames[k] += result[k]
            if result["blank"] or result["partial"] or result["changed"]:
                failures.append(dict(turn=i, page=index + 1, **result))
            if i % 25 == 0:
                checkpoint(i)
        if i % 25:
            checkpoint(i)
        network["pending"] = len(pending)
        if not args.inspect_pixels:
            frames["changed"] = None
        report = {
            "browser": browser.call("Browser.getVersion")["product"],
            "pages": count, "viewport": [width, height], "dpr": dpr, "seed": args.seed,
            "dwell_ms": args.dwell_ms, "settings": settings, "first_ms": percentiles(first),
            "first_open_ms": round(first[0], 2),
            "turn_ms": {k: percentiles(v) for k, v in timings.items()},
            "animation_frames": frames, "archive": network, "samples": samples,
            "failures": len(failures), "examples": failures[:10],
        }
        if args.shots:
            report["quality_page"] = args.quality_page
            report["quality"] = capture_quality(client, args)
        return report
