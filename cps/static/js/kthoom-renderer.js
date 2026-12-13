/* eslint-env es6 */
/* global kthoom, kthoomHalftone, kthoomRenderStats, getSafeCanvasLimits, applyCanvasBackingSize,
          closeImageBitmap, releaseImageFileData, canUseImageBitmap, ensureImageFileURL,
          applyAutoContrast, applyAutoLevels, applyLightSharpen, recordRenderSample, calibre */
/* exported comicRenderer */

// Nothing in this module draws into the currently displayed canvas.
var comicRenderer = (function() {
    "use strict";
    let worker;
    let disabled = false;
    let sequence = 0;
    const requests = new Map();

    function failWorker() {
        disabled = true;
        if (worker) worker.terminate();
        worker = null;
        requests.forEach((request) => request.reject(new Error("Renderer unavailable")));
        requests.clear();
    }

    function startWorker() {
        if (worker) return true;
        if (disabled || !window.Worker || !window.OffscreenCanvas || !calibre.renderWorker) return false;
        try {
            const url = new URL(calibre.renderWorker, location.href);
            url.searchParams.set("filter", new URL(calibre.halftone, location.href).search);
            worker = new Worker(url);
            worker.onerror = failWorker;
            worker.onmessageerror = failWorker;
            worker.onmessage = function(event) {
                const result = event.data;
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
            failWorker();
            return false;
        }
    }

    /** Transfer ownership. Abort invalidates the reply even when a native operation cannot stop. */
    function processBitmap(job, bitmap, width, height, descreen) {
        const id = ++sequence;
        return new Promise((resolve, reject) => {
            const timeout = setTimeout(failWorker, 15000);
            job.cancelWorker = function() {
                if (!requests.delete(id)) return;
                worker.postMessage({cancel: id});
                reject(new Error("Cancelled"));
            };
            requests.set(id, {resolve, reject});
            job.clearWorker = function() {
                clearTimeout(timeout);
                job.cancelWorker = null;
                requests.delete(id);
            };
            worker.postMessage({id, bitmap, width, height, descreen, tiled: job.tiled,
                algorithm: job.view.algorithm}, [bitmap]);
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

    /** Layout is computed in device pixels first. Only CSS coordinates can be fractional. */
    function sizeFor(view, naturalW, naturalH) {
        const swap = view.rotation % 2;
        const w = swap ? naturalH : naturalW;
        const h = swap ? naturalW : naturalH;
        const sx = view.width / w;
        const sy = view.height / h;
        let scale = Math.min(sx, sy);
        if (view.fitMode === kthoom.Key.W) scale = sx;
        if (view.fitMode === kthoom.Key.H) scale = sy;
        if (view.fitMode === kthoom.Key.N) scale = Math.min(scale, 1);
        const limits = getSafeCanvasLimits();
        const safe = Math.min(scale, limits.edge / Math.max(w, h), Math.sqrt(limits.pixels / (w * h)));
        const width = Math.max(1, Math.floor((w * safe) + 0.00001));
        const height = Math.max(1, Math.floor((h * safe) + 0.00001));
        return {width, height, scale: safe, limited: safe < scale,
            rawWidth: swap ? height : width, rawHeight: swap ? width : height};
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
        if (!ctx) throw new Error("Canvas unavailable");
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
            img = await decode(imageFile);
            check(job);
            const timing = {decodeMs: performance.now() - start, workerMs: 0};
            const size = sizeFor(view, img.width, img.height);
            const limits = getSafeCanvasLimits();
            const nearNative = size.scale > 1.0001 && size.scale < 1.5 && view.upscaleMode === "best";
            const descreen = view.descreen && (size.scale < 0.9999 || nearNative);
            job.tiled = descreen && (Math.max(img.width, img.height) > limits.edge ||
                img.width * img.height > limits.pixels);
            const meta = {
                pageIndex: job.index, naturalW: img.width, naturalH: img.height,
                pageDisplay: view.pageDisplay, fitMode: view.fitMode, rotateTimes: view.rotation,
                hflip: view.hflip, vflip: view.vflip, dispScale: size.scale, isUpscale: size.scale > 1.0001,
                upscaleMode: view.upscaleMode, algorithm: "native", descreen: view.descreen,
                tiles: 0, worker: false, timing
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
            if ((size.scale < 0.9999 || nearNative) && img.close && startWorker()) {
                try {
                    const result = await processBitmap(job, img, size.rawWidth, size.rawHeight, descreen);
                    dispose(img);
                    img = result.bitmap;
                    kthoomRenderStats.imageBitmapsOpened++;
                    meta.worker = true;
                    timing.workerMs = result.elapsedMs;
                    meta.tiles = result.tiles;
                    meta.algorithm = result.algorithm;
                } catch (err) {
                    check(job);
                    dispose(img);
                    img = null;
                    kthoomRenderStats.workerFallbacks++;
                    img = await decode(imageFile);
                }
            }
            check(job);
            if (!meta.worker && descreen && window.kthoomHalftone) {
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
