/* eslint-env worker, es6 */
"use strict";

const version = new URL(self.location.href).searchParams.get("filter");
importScripts("kthoom-halftone.js" + (version && version.startsWith("?") ? version : ""));

// Load in parallel with the first native decode. A missing module is harmless.
if (self.kthoomHalftone && typeof self.kthoomHalftone.loadWasm === "function") {
    self.kthoomHalftone.loadWasm("kthoom-halftone.wasm?q=5e37faab");
}

const layoutVersion = new URL(self.location.href).searchParams.get("layout");
importScripts("kthoom-layout.js" + (layoutVersion && layoutVersion.startsWith("?") ? layoutVersion : ""));

const jobs = new Map();

// Only one render runs at a time. A posted task lets the worker service
// cancellations between crops without accumulating nested timer delays.
const pauses = typeof MessageChannel === "function" ? new MessageChannel() : null;
function yieldTask() {
    return new Promise((resolve) => {
        if (!pauses) {
            setTimeout(resolve, 0);
            return;
        }
        pauses.port1.onmessage = resolve;
        pauses.port2.postMessage(null);
    });
}

/**
 * Use two extra rows of tiles at each edge for mask neighbours and feathering.
 * Read the next band before writing this one, so the halo always sees original
 * pixels. Peak readback memory is bounded independently of the page height.
 */
async function filterSource(ctx, width, height, job) {
    const band = 384;
    const halo = 32;
    let pending = null;
    let count = 0;
    let lastYield = performance.now();
    for (let y = 0; y < height; y += band) {
        const top = Math.max(0, y - halo);
        const bottom = Math.min(height, y + band + halo);
        const pixels = ctx.getImageData(0, top, width, bottom - top);
        if (pending) {
            ctx.putImageData(pending.data, 0, pending.top, 0, pending.start, width, band);
        }
        const tiles = self.kthoomHalftone.apply(pixels, y - top, y - top + band,
            Math.min(job.width / width, job.height / height));
        count += tiles;
        pending = tiles ? {data: pixels, top, start: y - top} : null;
        if (performance.now() - lastYield >= 12) {
            await yieldTask();
            if (job.cancelled) {
                return 0;
            }
            lastYield = performance.now();
        }
    }
    if (pending) {
        ctx.putImageData(pending.data, 0, pending.top, 0, pending.start, width, band);
    }
    return count;
}

/** Resample to device pixels once, optionally using half-size prefilters. */
async function renderBitmap(job) {
    const {id, bitmap, size, decodeMs} = job;
    const {rawWidth: width, rawHeight: height, descreen} = size;
    Object.assign(job, {width, height, algorithm: job.view.algorithm, tiled: size.tiled});
    const start = performance.now();
    const initialBands = self.kthoomHalftone.wasmBands || 0;
    let source = bitmap;
    let tiles = 0;
    try {
        if (job.tiled) {
            source = new OffscreenCanvas(width, height);
            tiles = await self.kthoomHalftone.drawTiled(bitmap, source, new OffscreenCanvas(1, 1), job,
                (w, h) => new OffscreenCanvas(w, h), yieldTask);
        } else if (descreen) {
            source = new OffscreenCanvas(bitmap.width, bitmap.height);
            const ctx = source.getContext("2d", {willReadFrequently: true});
            ctx.drawImage(bitmap, 0, 0);
            bitmap.close();
            tiles = await filterSource(ctx, source.width, source.height, job);
            if (job.cancelled) {
                self.postMessage({id, cancelled: true});
                return;
            }
        }

        // One high-quality draw suppressed more screen ripple than staged
        // halving on the reference scans. Keep staged reduction for engines
        // without a quality hint. Both paths are independent of descreening.
        const target = job.tiled ? source : new OffscreenCanvas(width, height);
        const ctx = target.getContext("2d");
        const staged = job.algorithm === "step" ||
            (job.algorithm === "auto" && !("imageSmoothingQuality" in ctx));
        let algorithm = job.tiled ? (job.tiledSteps ? "tiled-step" : "tiled") : "native";
        while (staged && source.width > width * 2 && source.height > height * 2) {
            const half = new OffscreenCanvas(Math.ceil(source.width / 2), Math.ceil(source.height / 2));
            half.getContext("2d").drawImage(source, 0, 0, half.width, half.height);
            if (source !== bitmap) {
                source.width = 0;
            }
            source = half;
            algorithm = "step";
        }
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        if (!job.tiled) ctx.drawImage(source, 0, 0, width, height);
        const result = target.transferToImageBitmap();
        const elapsedMs = performance.now() - start;
        try {
            const wasmBands = (self.kthoomHalftone.wasmBands || 0) - initialBands;
            self.postMessage({id, size, decodeMs, bitmap: result, tiles, algorithm, elapsedMs, wasmBands}, [result]);
        } catch (error) {
            result.close();
            throw error;
        }
    } finally {
        bitmap.close();
        if (source !== bitmap) {
            source.width = 0;
        }
    }
}

// Only two decodes may be outstanding (one on low-memory devices). Keep
// cancelled native decodes accounted for until the browser settles them.
let decoding = 0;
let rendering = false;

async function decodePage(job) {
    decoding++;
    job.decoding = true;
    const start = performance.now();
    try {
        job.bitmap = await createImageBitmap(job.blob);
        job.decodeMs = performance.now() - start;
        if (job.cancelled) {
            job.bitmap.close();
            jobs.delete(job.id);
        } else {
            job.size = self.kthoomLayout(job.view, job.bitmap.width, job.bitmap.height, job.limits, job.keys);
        }
    } catch (error) {
        if (job.bitmap) job.bitmap.close();
        jobs.delete(job.id);
        if (!job.cancelled) self.postMessage({id: job.id, error: error.message});
    } finally {
        job.blob = null;
        job.decoding = false;
        decoding--;
        if (job.cancelled) self.postMessage({id: job.id, cancelled: true});
        prepareBitmap();
    }
}

async function processPage(job) {
    rendering = true;
    job.running = true;
    try {
        if (!job.size.descreen && job.size.scale >= 0.9999) {
            // Native and AI pages still need their original decoded bitmap.
            self.postMessage({id: job.id, bitmap: job.bitmap, size: job.size, decodeMs: job.decodeMs,
                elapsedMs: 0, tiles: 0, algorithm: "native"}, [job.bitmap]);
        } else {
            await renderBitmap(job);
        }
    } catch (error) {
        job.bitmap.close();
        if (!job.cancelled) self.postMessage({id: job.id, error: error.message});
    } finally {
        jobs.delete(job.id);
        rendering = false;
        prepareBitmap();
    }
}

/** Overlap native decoding with filtering but serialize scratch canvases. */
function prepareBitmap() {
    for (const job of jobs.values()) {
        if (job.cancelled || job.running || job.decoding) continue;
        if (job.bitmap) {
            if (!rendering) {
                processPage(job);
                return;
            }
        } else if (decoding < job.parallel) {
            decodePage(job);
        }
    }
}

self.onmessage = function(event) {
    const data = event.data;
    if ("cancel" in data) {
        const job = jobs.get(data.cancel);
        if (job) {
            job.cancelled = true;
            // Native decoding cannot be aborted. Let decodePage acknowledge it on settlement.
            if (!job.decoding) self.postMessage({id: job.id, cancelled: true});
            if (!job.running && !job.decoding) {
                if (job.bitmap) job.bitmap.close();
                jobs.delete(job.id);
            }
        }
    } else {
        jobs.set(data.id, data);
    }
    prepareBitmap();
};
