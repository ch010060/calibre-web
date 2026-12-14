/* eslint-env es6 */
/* global kthoom, kthoomHalftone, kthoomRenderStats, getSafeCanvasLimits, applyCanvasBackingSize,
          closeImageBitmap, releaseImageFileData, canUseImageBitmap, ensureImageFileURL,
          applyAutoContrast, applyAutoLevels, applyLightSharpen, recordRenderSample, calibre */
/* exported comicRenderer */

// Nothing in this module draws into the currently displayed canvas.
var comicRenderer = (function() {
    "use strict";
    const workers = [];
    let disabled = false;
    let singleWorker = false;
    let sequence = 0;
    const requests = new Map();
    // A cancelled two-slot job can still be decoding after its promise rejects.
    const twoSlotJobs = new Set();

    function failWorker() {
        disabled = true;
        workers.forEach((worker) => worker.terminate());
        workers.length = 0;
        kthoomRenderStats.workerCount = 0;
        twoSlotJobs.clear();
        requests.forEach((request) => request.reject(new Error("Renderer unavailable")));
        requests.clear();
    }

    function startWorker(slot = 0) {
        if (workers[slot]) return true;
        if (slot && singleWorker) return false;
        if (disabled || !window.Worker || !window.OffscreenCanvas || !calibre.renderWorker) return false;
        try {
            const url = new URL(calibre.renderWorker, location.href);
            url.searchParams.set("layout", new URL(calibre.renderLayout, location.href).search);
            url.searchParams.set("filter", new URL(calibre.halftone, location.href).search);
            const worker = new Worker(url);
            workers[slot] = worker;
            kthoomRenderStats.workerCount = workers.length;
            worker.onerror = failWorker;
            worker.onmessageerror = failWorker;
            worker.onmessage = function(event) {
                const result = event.data;
                twoSlotJobs.delete(result.id);
                const request = requests.get(result.id);
                if (!request) {
                    if (result.bitmap) result.bitmap.close();
                    return;
                }
                requests.delete(result.id);
                if (result.bitmap) request.resolve(result);
                else request.reject(new Error(result.error || "Cancelled"));
            };
            return true;
        } catch (err) {
            if (slot === 0) failWorker();
            else singleWorker = true;
            return false;
        }
    }

    /** Clone the immutable Blob handle. Keep it available for a failed worker decode. */
    function processBitmap(job, blob) {
        const id = ++sequence;
        const limits = getSafeCanvasLimits();
        const {parallel, paired: allowPair} = job.capacity || {parallel: 1};
        // Only start a second worker if a spread already has two budgeted jobs.
        // Keep native decodes bounded across both workers, even on cancellation.
        const paired = allowPair && job.view.pageDisplay === 2;
        const busy = paired && Array.from(requests.values()).some((r) => r.worker === workers[0]);
        const worker = busy && !twoSlotJobs.size && startWorker(1) ? workers[1] : workers[0];
        const slots = paired || workers.length === 2 ? 1 : parallel;
        return new Promise((resolve, reject) => {
            const timeout = setTimeout(failWorker, 15000);
            job.cancelWorker = function() {
                if (!requests.delete(id)) return;
                worker.postMessage({cancel: id});
                reject(new Error("Cancelled"));
            };
            requests.set(id, {resolve, reject, worker});
            job.clearWorker = function() {
                clearTimeout(timeout);
                job.cancelWorker = null;
                requests.delete(id);
            };
            worker.postMessage({id, blob, view: job.view, limits, keys: kthoom.Key, parallel: slots});
            if (slots === 2) twoSlotJobs.add(id);
        }).finally(() => job.clearWorker());
    }

    function loadImage(url) {
        return new Promise((resolve, reject) => {
            const img = new Image();
            img.onload = () => resolve(img);
            img.onerror = () => reject(new Error("Image decode failed"));
            img.src = url;
        });
    }

    async function decode(imageFile) {
        if (imageFile.blob && canUseImageBitmap(imageFile.mimeType)) {
            try {
                const bitmap = await createImageBitmap(imageFile.blob);
                kthoomRenderStats.imageBitmapsOpened++;
                return bitmap;
            } catch (err) {
                // Some browsers decode more codecs with an HTMLImageElement.
            }
        }
        return loadImage(ensureImageFileURL(imageFile));
    }

    function check(job) {
        if (job.cancelled) throw new Error("Cancelled");
    }

    function dispose(img) {
        if (img && img.close) closeImageBitmap(img);
    }

    async function serverUpscale(job, size) {
        const url = new URL(calibre.srUrl, location.href);
        url.searchParams.set("page", job.index);
        url.searchParams.set("tw", size.rawWidth);
        url.searchParams.set("th", size.rawHeight);
        const controller = new AbortController();
        job.abortSR = () => controller.abort();
        const timer = setTimeout(job.abortSR, 4000);
        try {
            const response = await fetch(url, {signal: controller.signal});
            if (!response.ok) throw new Error("SR unavailable");
            const bitmap = await createImageBitmap(await response.blob());
            kthoomRenderStats.imageBitmapsOpened++;
            return bitmap;
        } finally {
            clearTimeout(timer);
            job.abortSR = null;
        }
    }

    /** Slow compatibility path for browsers without transferable ImageBitmap or OffscreenCanvas. */
    async function localFilter(img, job, size) {
        const scratch = document.createElement("canvas");
        if (job.tiled) {
            const target = document.createElement("canvas");
            target.width = size.rawWidth;
            target.height = size.rawHeight;
            const tiles = await kthoomHalftone.drawTiled(img, target, scratch, job,
                (width, height) => Object.assign(document.createElement("canvas"), {width, height}));
            return {bitmap: target, tiles, algorithm: job.tiledSteps ? "tiled-step" : "tiled"};
        }
        scratch.width = img.width;
        scratch.height = img.height;
        const ctx = scratch.getContext("2d", {willReadFrequently: true});
        ctx.drawImage(img, 0, 0);
        const data = ctx.getImageData(0, 0, img.width, img.height);
        const tiles = kthoomHalftone.apply(data, 0, img.height,
            Math.min(size.rawWidth / img.width, size.rawHeight / img.height));
        if (tiles) ctx.putImageData(data, 0, 0);
        return {bitmap: scratch, tiles, algorithm: "native"};
    }

    /** Finish scaling before rotation. The final blit has no fractional source rectangle. */
    function draw(img, job, size, meta, timing) {
        const view = job.view;
        const canvas = document.createElement("canvas");
        canvas.className = "mainImage";
        applyCanvasBackingSize(canvas, size, view.dpr, meta, timing);
        const ctx = canvas.getContext("2d", {willReadFrequently: view.dipMode !== "disabled"});
        if (!ctx) throw new DOMException("Canvas unavailable", "CanvasAllocationError");
        const start = performance.now();
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.translate(size.width / 2, size.height / 2);
        ctx.rotate(Math.PI / 2 * view.rotation);
        ctx.scale(view.hflip ? -1 : 1, view.vflip ? -1 : 1);
        ctx.drawImage(img, -size.rawWidth / 2, -size.rawHeight / 2, size.rawWidth, size.rawHeight);
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        timing.drawMs = performance.now() - start;
        const post = performance.now();
        if (view.dipMode === "autocontrast") applyAutoContrast(canvas);
        if (view.dipMode === "autolevels") applyAutoLevels(canvas);
        // Near-native fractional resizes make screen patterns especially prone
        // to ringing. Never sharpen the page just to compensate for a few pixels.
        if (size.scale >= 1.5 && view.upscaleMode === "best") applyLightSharpen(canvas);
        timing.postProcessMs = performance.now() - post;
        return canvas;
    }

    async function render(job, imageFile) {
        let img;
        const start = performance.now();
        const view = job.view;
        try {
            const timing = {decodeMs: 0, workerMs: 0};
            let result;
            if (imageFile.blob && canUseImageBitmap(imageFile.mimeType) && startWorker()) {
                try {
                    result = await processBitmap(job, imageFile.blob);
                } catch (err) {
                    check(job);
                    kthoomRenderStats.workerFallbacks++;
                }
            }
            let size;
            if (result) {
                img = result.bitmap;
                kthoomRenderStats.imageBitmapsOpened++;
                size = result.size;
                timing.decodeMs = result.decodeMs;
                timing.workerMs = result.elapsedMs;
            } else {
                const decoding = performance.now();
                img = await decode(imageFile);
                timing.decodeMs = performance.now() - decoding;
                size = self.kthoomLayout(view, img.width, img.height, getSafeCanvasLimits(), kthoom.Key);
            }
            check(job);
            job.tiled = size.tiled;
            const meta = {
                pageIndex: job.index, naturalW: size.naturalW, naturalH: size.naturalH,
                pageDisplay: view.pageDisplay, fitMode: view.fitMode, rotateTimes: view.rotation,
                hflip: view.hflip, vflip: view.vflip, dispScale: size.scale, isUpscale: size.scale > 1.0001,
                upscaleMode: view.upscaleMode, algorithm: result ? result.algorithm : "native", descreen: view.descreen,
                tiles: result ? result.tiles : 0, wasmBands: (result && result.wasmBands) || 0, worker: !!result, timing
            };
            if (meta.isUpscale && view.upscaleMode === "ai" && calibre.srUrl &&
                /^(cbz|zip)$/i.test(calibre.archiveType) && window.AbortController && window.createImageBitmap) {
                try {
                    const sr = await serverUpscale(job, size);
                    dispose(img);
                    img = sr;
                    meta.algorithm = "server";
                } catch (err) {
                    check(job);
                    // The original decode remains available until SR succeeds.
                }
            }
            check(job);
            if (!meta.worker && size.descreen && window.kthoomHalftone) {
                try {
                    const result = await localFilter(img, job, size);
                    dispose(img);
                    img = result.bitmap;
                    meta.tiles = result.tiles;
                    meta.algorithm = result.algorithm;
                } catch (err) {
                    // Tainted or memory-constrained canvases can still use the original image.
                    kthoomRenderStats.filterFallbacks++;
                }
            }
            check(job);
            const canvas = draw(img, job, size, meta, timing);
            timing.totalMs = performance.now() - start;
            recordRenderSample(meta);
            return canvas;
        } finally {
            dispose(img);
            releaseImageFileData(imageFile);
        }
    }

    return {render};
})();
