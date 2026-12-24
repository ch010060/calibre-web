/* eslint-env node, es6 */
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

const script = fs.readFileSync(path.resolve(__dirname, "../../cps/static/js/kthoom-pages.js"), "utf8");

// Drive the actual queue with a controlled clock and a renderer with no native
// image allocations. Simulated canvas dimensions can exceed a device's budget.
function reader({prefetch, deviceMemory = 8, connection, source = 1000, size = 600, ipad = false, rawSize = 1024,
    pageDisplay = 0, ms = 10, blocked = -1, manualFrames = false, hardwareConcurrency,
    phone = false, zip = ipad || phone, readMs = [], hidden = false} = {}) {
    const reads = [];
    const priorities = [];
    const commits = [];
    const frames = [];
    let observe;
    class IntersectionObserver {
        constructor(callback) {
            observe = callback;
        }
        observe() {}
        unobserve() {}
        disconnect() {}
    }
    const stats = {prefetchPrepared: 0, commits: 0, prefetchUsed: 0, prefetchEvicted: 0, prefetchStale: 0};
    const settings = {prefetch, pageDisplay, descreen: true, direction: 1};
    let now = 0;
    let timer;
    let unblock;
    let active = 0;
    let peak = 0;
    const node = () => ({
        classList: {toggle() {}, add() {}, remove() {}, contains: () => false},
        style: {setProperty() {}}, dataset: {}, parentNode: {replaceChild() {}},
        addEventListener() {}, getBoundingClientRect: () => ({width: 1400, left: 0, top: 0})
    });
    const entries = Array.from({length: 50}, (_, i) => ({
        server: !zip, _raw: zip ? {} : null, name: String(i),
        size_compressed: zip ? rawSize / 2 : 0, size_uncompressed: zip ? rawSize : 0,
        readData(done, signal, priority) {
            reads.push(i);
            priorities.push(priority);
            now += readMs[i] || 0;
            done(zip ? new ArrayBuffer(rawSize) : {filename: String(i)});
        }
    }));
    const env = {
        document: {getElementById: node, hidden}, window: {devicePixelRatio: 1, IntersectionObserver},
        isLikelyIOSWebKit: () => ipad || phone,
        IntersectionObserver, innerHeight: size,
        settings, navigator: {connection, deviceMemory, hardwareConcurrency, userAgent: ipad ? "iPad" : "Desktop"},
        kthoom: {ImageFile: class {
            constructor(file) {
                Object.assign(this, file);
            }
        }},
        kthoomRenderStats: stats,
        imageFiles: [], thumbnailReady: [], totalImages: entries.length,
        getSpreadIndices: (i) => pageDisplay === 2 ? [i - (i % 2), i - (i % 2) + 1] : [i],
        performance: {now: () => now}, requestAnimationFrame: manualFrames ? (f) => frames.push(f) : queueMicrotask,
        setTimeout(f) {
            timer = f;
        },
        clearTimeout() {
            timer = null;
        },
        onPageCommitted() {
            commits.push(env.currentImage);
        },
        setThumbnailFromDecodedImage(i) {
            env.thumbnailReady[i] = true;
        },
        comicRenderer: {
            async render(job) {
                active++;
                peak = Math.max(active, peak);
                if (job.index === blocked) {
                    await new Promise((resolve) => {
                        unblock = resolve;
                    });
                }
                await Promise.resolve();
                active--;
                return Object.assign(node(), {width: size, height: size, __kthoomRender: {
                    naturalW: source, naturalH: source, timing: {decodeMs: ms / 2, workerMs: ms / 2}
                }});
            }
        }
    };
    vm.runInNewContext(script, env);
    const slots = entries.map(node);
    const queue = env.createPageQueue(entries, slots);
    const flush = () => new Promise((resolve) => setImmediate(resolve));
    return {
        stats, reads, priorities, commits, settings, frames, thumbs: env.thumbnailReady,
        async inView(i) {
            slots[i].dataset.page = i;
            observe([{target: slots[i], isIntersecting: true}]);
            await flush();
        },
        peak: () => peak,
        async turn(index, elapsed = 1000) {
            now += elapsed;
            env.currentImage = index;
            queue.request();
            await flush();
        },
        async settle() {
            unblock();
            await flush();
        },
        async idle() {
            timer();
            await flush();
        }
    };
}

test("closed TOC never schedules thumbnail work for displayed or prefetched pages", async () => {
    const r = reader({prefetch: 0, manualFrames: true});
    await r.turn(0);
    r.frames.shift()();
    assert.deepEqual(r.commits, [0]);
    assert.equal(r.thumbs.length, 0);
    await r.turn(1);
    r.frames.shift()();
    assert.deepEqual(r.commits, [0, 1]);
    assert.equal(r.thumbs.length, 0);
    assert.deepEqual(r.reads, [0, 1]);
    assert.equal(r.frames.length, 0);
    const warm = reader({prefetch: 2});
    await warm.turn(0);
    assert.equal(warm.stats.prefetchPrepared, 2);
    assert.equal(warm.thumbs.length, 0);
});

test("visible long-strip neighbors remain required under data saver", async () => {
    const r = reader({pageDisplay: 1, connection: {saveData: true}});
    await r.turn(1);
    await r.inView(2);
    await r.inView(0);
    assert.deepEqual(r.reads, [1, 2, 0]);
    assert.deepEqual(r.commits, [1]);
    assert.equal(r.stats.inFlightBytes, 0);
});

test("a new visible strip page displaces speculative work", async () => {
    const r = reader({pageDisplay: 1, blocked: 2, prefetch: 1});
    await r.turn(1);
    await r.inView(0);
    assert.deepEqual(r.reads, [1, 2, 0]);
    assert.equal(r.stats.prefetchStale, 1);
    r.settings.prefetch = 0;
    await r.settle();
    assert.equal(r.stats.inFlightBytes, 0);
    assert.equal(r.stats.cacheBytes, 2 * 600 * 600 * 4);
});

test("reclaim old history to continue prefetching on a small device", async () => {
    const r = reader({deviceMemory: 2, source: 2450, size: 1000, prefetch: 1});
    for (let i = 0; i < 35; i++) await r.turn(i);
    assert.equal(r.stats.prefetchUsed, 34);
    assert.equal(r.stats.prefetchPrepared, 35);
    assert.equal(r.reads.length, 36);
    assert.ok(r.stats.cacheBytes <= r.stats.cacheBudget);
    assert.ok(r.stats.prefetchEvicted > 0);
});

test("prefetch follows book indices in both directions, including reverse spreads", async () => {
    const r = reader({pageDisplay: 2, prefetch: 2});
    await r.turn(10);
    assert.deepEqual(r.reads, [10, 11, 12, 13]);
    await r.turn(8);
    assert.deepEqual(r.reads.slice(-4), [8, 9, 7, 6]);
    assert.equal(r.stats.prefetchDirection, -1);
    await r.turn(6);
    assert.deepEqual(r.reads.slice(-2), [5, 4]);
    assert.deepEqual(r.commits, [10, 8, 6]);
    await r.turn(8);
    assert.equal(r.stats.prefetchDirection, 1);
    assert.equal(r.stats.prefetchUsed, 2);
});

test("a larger budget retains visited spreads across a short reread, without extra prefetch", async () => {
    const r = reader({pageDisplay: 2, prefetch: 0, size: 1800, source: 2600});
    r.settings.cacheMiB = 512;
    for (let i = 0; i <= 16; i += 2) await r.turn(i);
    assert.equal(r.reads.length, 18);
    for (let i = 6; i <= 16; i += 2) await r.turn(i);
    assert.equal(r.reads.length, 18);
    assert.equal(r.stats.prefetchPrepared, 0);
    r.settings.cacheMiB = 128;
    await r.turn(16);
    assert.ok(r.stats.cacheBytes <= r.stats.cacheBudget);
    await r.turn(6);
    assert.equal(r.reads.length, 20);
});

test("start both halves of the next spread but keep a partial result off screen", async () => {
    const r = reader({pageDisplay: 2, prefetch: 4, blocked: 2});
    await r.turn(0);
    assert.deepEqual(r.reads, [0, 1, 2, 3]);
    assert.equal(r.stats.prefetchPrepared, 1);
    await r.turn(2, 120);
    assert.deepEqual(r.commits, [0]);
    await r.settle();
    assert.deepEqual(r.commits, [0, 2]);
    assert.equal(r.stats.prefetchUsed, 1);
    assert.equal(r.peak(), 2);
    assert.ok(r.stats.estimatedPeakBytes <= r.stats.cacheBudget);
});

test("never speculate outside the budget or the user's page limit", async () => {
    for (const options of [{deviceMemory: 2}, {prefetch: 1}, {connection: {downlink: 0.8}},
        {deviceMemory: 4, source: 3000}]) {
        const r = reader(Object.assign({pageDisplay: 2, prefetch: 2, blocked: 2}, options));
        await r.turn(0);
        assert.deepEqual(r.reads, [0, 1, 2]);
        // The very first required page can exceed the estimate on small devices.
        assert.ok(r.stats.inFlightBytes + r.stats.cacheBytes <= r.stats.cacheBudget);
        await r.settle();
        assert.equal(r.stats.inFlightBytes, 0);
        assert.equal(r.reads.length, options.prefetch === 1 || options.connection ? 3 : 4);
    }
});

test("user and network limits bound the adaptive window", async () => {
    for (const [options, count] of [
        [{}, 5], [{prefetch: 0}, 0], [{prefetch: 99}, 20],
        [{connection: {saveData: true}}, 0], [{connection: {downlink: 2}}, 2],
        [{deviceMemory: 2}, 5], [{ms: 280}, 2]
    ]) {
        const r = reader(options);
        await r.turn(4);
        assert.equal(r.reads.length, 1 + count);
        assert.equal(r.stats.inFlightBytes, 0);
    }
    const r = reader({ms: 120});
    await r.turn(5);
    await r.turn(4, 100);
    await r.turn(3, 100);
    assert.equal(r.stats.prefetchWindow, 1);
    assert.equal(r.stats.pageCostMs, 120);
    await r.turn(2, 2000);
    assert.equal(r.stats.prefetchWindow, 2); // At the beginning of the book.
    await r.turn(30);
    assert.equal(r.stats.prefetchWindow, 0);
    assert.equal(r.reads.at(-1), 30);
    await r.idle();
    assert.deepEqual(r.reads.slice(-5), [31, 32, 33, 34, 35]);
});

test("iPad keeps its full window under slow decoding, rapid turns and low bandwidth hints", async () => {
    const r = reader({ipad: true, prefetch: 20, ms: 500, connection: {downlink: 1}, pageDisplay: 2});
    await r.turn(0);
    assert.equal(r.stats.cacheBudget, 128 << 20);
    assert.equal(r.peak(), 1);
    assert.equal(r.stats.prefetchPrepared, 20);
    assert.deepEqual(r.priorities, ["auto", "auto", ...Array(20).fill("low")]);
    await r.turn(2, 80);
    await r.turn(4, 80);
    assert.equal(r.stats.prefetchWindow, 20);
    assert.equal(r.stats.prefetchUsed, 4);
    assert.equal(r.reads.length, 26);
    await r.turn(2);
    assert.equal(r.stats.prefetchWindow, 2);
    assert.equal(r.stats.prefetchDirection, -1);
    const saver = reader({ipad: true, prefetch: 20, connection: {saveData: true}});
    await saver.turn(0);
    assert.deepEqual(saver.reads, [0]);
});

test("iPhone buffers only the adjacent ZIP page after two slow reads and stops after two fast reads", async () => {
    const r = reader({phone: true, deviceMemory: 2, source: 4500, size: 1800, prefetch: 5,
        rawSize: 1048576, readMs: [30, 29, 30, 30, 18, 19, 18, 18]});
    for (let i = 0; i < 8; i++) {
        await r.turn(i);
        const buffered = i >= 3 && i < 7 ? 1 : 0;
        assert.equal(r.stats.prefetchBuffered, buffered);
        assert.equal(r.reads.length, i + 1 + buffered);
        assert.ok(r.stats.cacheBytes <= r.stats.cacheBudget);
    }
    assert.deepEqual(r.reads, [0, 1, 2, 3, 4, 5, 6, 7]);
    assert.deepEqual(r.priorities, ["auto", "auto", "auto", "auto", "low", "low", "low", "low"]);
});

test("slow ZIP reads respect phone, layout, network, visibility and memory limits", async () => {
    for (const options of [{phone: false, zip: true}, {prefetch: 0}, {connection: {saveData: true}},
        {hidden: true}, {pageDisplay: 1}, {pageDisplay: 2}, {rawSize: 9 * 1048576}, {deviceMemory: 4}]) {
        const r = reader(Object.assign({phone: true, deviceMemory: 2, source: 4500, size: 1800,
            prefetch: 5, readMs: [50, 50, 50, 50]}, options));
        await r.turn(0);
        await r.turn(1);
        assert.equal(r.stats.prefetchBuffered, 0, JSON.stringify(options));
    }
});

test("iPhone drops a speculative page on reversal and honors a changed window", async () => {
    const r = reader({phone: true, deviceMemory: 2, source: 4500, size: 1800,
        prefetch: 5, readMs: [45, 45, 45, 45, 45]});
    await r.turn(2);
    await r.turn(3);
    assert.deepEqual(r.reads, [2, 3, 4]);
    await r.turn(2);
    assert.deepEqual(r.reads, [2, 3, 4, 1]);
    assert.equal(r.stats.prefetchBuffered, 1);
    r.settings.prefetch = 0;
    await r.turn(1);
    assert.deepEqual(r.reads, [2, 3, 4, 1]);
    assert.equal(r.stats.prefetchBuffered, 0);
});

test("iPad buffers ZIP originals when a decoded page cannot fit, then consumes them once", async () => {
    const r = reader({ipad: true, prefetch: 5, source: 4500, size: 1800});
    await r.turn(0);
    assert.equal(r.stats.prefetchPrepared, 0);
    assert.equal(r.stats.prefetchBuffered, 5);
    assert.deepEqual(r.reads, [0, 1, 2, 3, 4, 5]);
    await r.turn(1);
    assert.deepEqual(r.reads, [0, 1, 2, 3, 4, 5, 6]);
    assert.equal(r.stats.prefetchBuffered, 5);
    assert.ok(r.stats.cacheBytes < r.stats.cacheBudget);
    await r.turn(32);
    assert.equal(r.stats.prefetchBuffered, 0);
    await r.idle();
    assert.equal(r.stats.prefetchBuffered, 5);
    r.settings.prefetch = 0;
    await r.turn(33);
    assert.equal(r.stats.prefetchBuffered, 0);
    assert.equal(r.stats.prefetchWindow, 0);
    assert.equal(r.stats.inFlightBytes, 0);
});

test("iPad does not redownload originals after a temporary foreground decode reservation", async () => {
    const r = reader({ipad: true, prefetch: 20, source: 3250, size: 1800, rawSize: 1048576});
    for (let i = 0; i <= 11; i++) {
        await r.turn(i, 200);
        assert.equal(r.stats.prefetchWindow, 20);
        assert.ok(r.stats.cacheBytes <= r.stats.cacheBudget);
        assert.equal(r.reads.length, 21 + i);
    }
    assert.equal(new Set(r.reads).size, 32);
});

test("a cache budget can enable parallel decoding independently of the page window", async () => {
    const r = reader({deviceMemory: 2, pageDisplay: 2, prefetch: 4});
    await r.turn(0);
    assert.equal(r.stats.prefetchPrepared, 4);
    assert.equal(r.stats.cacheBudget, 64 * 1048576);
    assert.equal(r.peak(), 1);
    r.settings.cacheMiB = 256;
    await r.turn(2);
    assert.equal(r.stats.cacheBudget, 256 * 1048576);
    assert.equal(r.peak(), 2);
    r.settings.cacheMiB = 0;
    await r.turn(4);
    assert.equal(r.stats.cacheBudget, 64 * 1048576);
});

test("a cold seek reclaims only enough old history to start both halves", async () => {
    const r = reader({pageDisplay: 2, hardwareConcurrency: 8, size: 1800, source: 2900, prefetch: 0, blocked: 16});
    r.settings.cacheMiB = 256;
    for (const page of [0, 2, 4, 6, 16]) await r.turn(page);
    assert.deepEqual(r.reads.slice(-2), [16, 17]);
    assert.deepEqual(r.commits, [0, 2, 4, 6]);
    assert.equal(r.stats.prefetchEvicted, 2);
    assert.ok(r.stats.estimatedPeakBytes <= r.stats.cacheBudget);
    await r.settle();
    await r.turn(6);
    await r.turn(4);
    assert.equal(r.reads.length, 10);
    assert.equal(r.stats.inFlightBytes, 0);
});

test("history survives when the second decode cannot be admitted", async () => {
    for (const [hardwareConcurrency, source] of [[2, 2900], [8, 3500]]) {
        const r = reader({pageDisplay: 2, hardwareConcurrency, source, size: 1800, prefetch: 0, blocked: 16});
        r.settings.cacheMiB = 256;
        for (const page of [0, 2, 4, 6, 16]) await r.turn(page);
        assert.deepEqual(r.reads.slice(-2), [7, 16]);
        assert.equal(r.stats.prefetchEvicted, 0);
        await r.turn(0);
        await r.settle();
        assert.equal(r.reads.length, 9);
        assert.equal(r.stats.inFlightBytes, 0);
    }
});

test("memory pressure serializes a spread and never blocks required pages", async () => {
    const r = reader({deviceMemory: 4, pageDisplay: 2, size: 2400, source: 4400});
    await r.turn(2);
    assert.equal(r.peak(), 1);
    assert.deepEqual(r.reads, [2, 3]);
    assert.ok(r.stats.estimatedPeakBytes > r.stats.cacheBudget);
    await r.turn(4);
    assert.deepEqual(r.commits, [2, 4]);
    await r.turn(6);
    assert.ok(r.stats.cacheBytes >= 2 * 2400 * 2400 * 4);
    assert.ok(r.stats.cacheBytes <= r.stats.cacheBudget);
    assert.ok(r.stats.prefetchEvicted > 0);
    assert.equal(r.stats.inFlightBytes, 0);
});

test("a superseded decode stays charged until it settles without replacing the target", async () => {
    const r = reader({blocked: 1, prefetch: 1});
    await r.turn(0);
    const reserved = r.stats.inFlightBytes;
    assert.ok(reserved > 0);
    await r.turn(2);
    assert.deepEqual(r.commits, [0, 2]);
    assert.equal(r.stats.inFlightBytes, reserved);
    assert.deepEqual(r.reads, [0, 1, 2]);
    await r.settle();
    assert.equal(r.stats.inFlightBytes, 0);
    assert.deepEqual(r.reads, [0, 1, 2, 3]);
    assert.deepEqual(r.commits, [0, 2]);
});
