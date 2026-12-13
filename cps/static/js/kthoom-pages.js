/* eslint-env es6 */
/* global comicRenderer, kthoom, settings, getSpreadIndices, currentImage, totalImages,
          kthoomRenderStats, imageFiles, thumbnailReady, setThumbnailFromDecodedImage,
          renderThumbnailFromImageFile, onPageCommitted, isLikelyIOSWebKit */
/* exported createPageQueue */

/**
 * Each queue belongs to one opened archive snapshot. Cache entries never cross opens.
 * Requested pages and committed canvases are separate until a whole spread is ready.
 */
function createPageQueue(entries, slots) {
    "use strict";
    const stats = kthoomRenderStats;
    const content = document.getElementById("mainContent");
    const cache = new Map();
    const jobs = new Map();
    const failed = new Set();
    const failedThumbnails = new Set();
    const thumbnails = new Set();
    const strip = new Set();
    const memory = navigator.deviceMemory || (isLikelyIOSWebKit() ? 2 : 4);
    const budget = (memory <= 2 ? 64 : memory <= 4 ? 128 : memory <= 8 ? 192 : 256) * 1048576;
    stats.cacheBudget = budget;
    let generation = 0;
    let displayed = [];
    let target = [];
    let committed = -1;
    let layout;
    let next = [];
    let bytes = 0;
    let scheduled = false;
    let bandwidth = 0;
    let scrolling = false;
    let stripObserver;
    let seekTimer;
    let seeking = false;
    const history = new Set();

    function getPrefetchAhead() {
        let n = Math.min(20, Math.max(0, parseInt(settings.prefetch, 10)));
        if (!Number.isFinite(n)) n = 5;
        const net = navigator.connection;
        if (net && net.saveData) return 0;
        const rate = bandwidth || (net && net.downlink);
        if (rate) n = Math.min(n, rate < 1 ? 1 : rate < 5 ? 2 : rate < 20 ? 3 : 20);
        if (memory <= 2) n = Math.min(n, 2);
        return n;
    }

    function snapshot() {
        const dpr = window.devicePixelRatio || 1;
        const rect = content.getBoundingClientRect();
        return {
            viewport: Math.round((rect.width || innerWidth) * dpr),
            height: Math.max(1, Math.floor((innerHeight - rect.top) * dpr)),
            left: rect.left * dpr, top: rect.top * dpr, dpr,
            gap: Math.max(0, Math.round((parseInt(settings.twoPagesGutter, 10) || 0) * dpr)),
            fitMode: settings.fitMode, pageDisplay: settings.pageDisplay,
            rotation: settings.rotateTimes, hflip: settings.hflip, vflip: settings.vflip,
            upscaleMode: settings.upscaleMode, dipMode: settings.dipMode,
            descreen: settings.descreen, algorithm: settings.resampling
        };
    }

    function viewFor(index) {
        const count = getSpreadIndices(index).length;
        const width = Math.max(1, Math.floor((layout.viewport - ((count - 1) * layout.gap)) / count));
        return Object.assign({width}, layout);
    }

    function key(index) {
        return JSON.stringify(viewFor(index));
    }

    function ready(index) {
        const item = cache.get(index);
        return item && item.key === key(index);
    }

    function release(canvas) {
        canvas.width = canvas.height = 1;
        canvas.__kthoomRender = null;
    }

    function evict(index) {
        const item = cache.get(index);
        if (!item) return;
        cache.delete(index);
        history.delete(index);
        bytes -= item.bytes;
        stats.cacheBytes = bytes;
        if (slots[index] !== item.canvas || !displayed.includes(index)) release(item.canvas);
        imageFiles[index] = null;
        stats.prefetchEvicted++;
    }

    function prune() {
        const activeStrip = layout.pageDisplay === 1;
        const keep = new Set(target.concat(next, displayed));
        if (activeStrip) strip.forEach((i) => keep.add(i));
        if (target[0] > 0) keep.add(target[0] - 1);
        // Recently visited pages share a small part of the budget. Never retain
        // speculative results outside the window solely because there is room.
        let spare = Math.min(budget * 0.4, 64 * 1048576);
        Array.from(history).reverse().forEach((i) => {
            if (keep.has(i) || !cache.has(i)) return;
            spare -= cache.get(i).bytes;
            if (spare >= 0) keep.add(i);
        });
        const farthest = Array.from(cache.keys()).sort((a, b) =>
            Math.abs(b - currentImage) - Math.abs(a - currentImage));
        farthest.forEach((i) => {
            if (displayed.includes(i) || target.includes(i) ||
                (strip.has(i) && content.classList.contains("long-strip"))) return;
            if (!keep.has(i) || !ready(i) || (bytes > budget && !strip.has(i))) evict(i);
        });
    }

    function cancel(job) {
        job.cancelled = true;
        jobs.delete(job.index);
        if (job.controller) job.controller.abort();
        if (job.cancelWorker) job.cancelWorker();
        if (job.abortSR) job.abortSR();
        stats.prefetchStale++;
    }

    /** Read on demand, including an abortable server-backed RAR fallback. */
    function read(job) {
        const entry = entries[job.index];
        const started = performance.now();
        return new Promise((resolve, reject) => {
            entry.readData((data, error) => {
                if (error || !data || job.cancelled) {
                    reject(error || new Error("Page unavailable"));
                    return;
                }
                try {
                    const ms = performance.now() - started;
                    if (entry.size_compressed && ms >= 20) {
                        const mbps = entry.size_compressed * 8 / (ms * 1000);
                        bandwidth = bandwidth ? (bandwidth * 0.7) + (mbps * 0.3) : mbps;
                    }
                    resolve(entry.server ? data : new kthoom.ImageFile({filename: entry.name, fileData: data}));
                } catch (err) {
                    reject(err);
                }
            }, job.controller && job.controller.signal);
        });
    }

    function install(index) {
        const canvas = cache.get(index).canvas;
        const old = slots[index];
        canvas.dataset.page = index;
        if (old !== canvas) {
            old.parentNode.replaceChild(canvas, old);
            if (stripObserver && layout.pageDisplay === 1) {
                stripObserver.unobserve(old);
                stripObserver.observe(canvas);
            }
            slots[index] = canvas;
            release(old);
        }
        if (canvas.prefetched) {
            canvas.prefetched = false;
            stats.prefetchUsed++;
        }
        canvas.classList.remove("hide");
    }

    /** Commit in one animation frame, without clearing or resizing any visible bitmap first. */
    function commit() {
        const previous = displayed;
        const isStrip = layout.pageDisplay === 1;
        const two = layout.pageDisplay === 2;
        const changedMode = content.classList.contains("long-strip") !== isStrip;
        if (changedMode) {
            slots.forEach((canvas) => canvas.classList.toggle("hide", !isStrip));
            strip.clear();
            if (stripObserver) {
                stripObserver.disconnect();
                if (isStrip) slots.forEach((canvas) => stripObserver.observe(canvas));
            }
        }
        content.classList.toggle("long-strip", isStrip);
        content.classList.toggle("two-pages", two);
        content.classList.toggle("manga-spread", two && settings.direction === 1);
        content.style.gap = (layout.gap / layout.dpr) + "px";
        content.style.maxHeight = (layout.height / layout.dpr) + "px";
        if (!isStrip) {
            previous.forEach((i) => {
                slots[i].classList.add("hide");
                // A resize may have replaced this cache entry just before a jump.
                const item = cache.get(i);
                if (!item || item.canvas !== slots[i]) release(slots[i]);
            });
        }
        target.forEach(install);
        if (isStrip) {
            cache.forEach((item, i) => {
                if (ready(i)) install(i);
            });
        }
        const width = target.reduce((sum, i) => sum + slots[i].width, (target.length - 1) * layout.gap);
        const offset = Math.round(layout.left + Math.max(0, (layout.viewport - width) / 2)) - layout.left;
        content.style.setProperty("--page-start", (offset / layout.dpr) + "px");
        content.style.setProperty("--page-top", ((Math.round(layout.top) - layout.top) / layout.dpr) + "px");
        displayed = target.slice();
        displayed.forEach((i) => {
            history.delete(i);
            history.add(i);
        });
        if (seeking) {
            // Start the idle interval after the new spread has actually appeared.
            seekTimer = setTimeout(() => {
                seeking = false;
                pump();
            }, 320);
        }
        committed = generation;
        stats.displayed = displayed.slice();
        stats.commits++;
        stats.committedPage = currentImage;
        onPageCommitted(scrolling);
        prune();
    }

    function scheduleCommit() {
        if (scheduled || committed === generation || !target.every(ready)) return;
        scheduled = true;
        const ticket = generation;
        requestAnimationFrame(() => {
            scheduled = false;
            if (ticket === generation && target.every(ready)) commit();
            pump();
        });
    }

    async function run(index, thumb) {
        const job = {index, thumb, view: viewFor(index), key: key(index),
            controller: window.AbortController ? new AbortController() : null};
        jobs.set(index, job);
        try {
            const file = await read(job);
            if (thumb) {
                await new Promise((resolve) => renderThumbnailFromImageFile(file, index, resolve));
                if (!job.cancelled && !thumbnailReady[index]) failedThumbnails.add(index);
                return;
            }
            const canvas = await comicRenderer.render(job, file);
            if (job.cancelled || job.key !== key(index)) {
                release(canvas);
                return;
            }
            const foreground = target.includes(index);
            const cost = canvas.width * canvas.height * 4;
            if (!foreground && bytes + cost > budget && !strip.has(index)) {
                failed.add(index);
                release(canvas);
                return;
            }
            evict(index);
            cache.set(index, {key: job.key, canvas, bytes: cost});
            bytes += cost;
            stats.cacheBytes = bytes;
            imageFiles[index] = {filename: file.filename};
            if (!foreground) {
                stats.prefetchPrepared++;
                canvas.prefetched = true;
                if (layout.pageDisplay === 1 && committed === generation) install(index);
            }
            if (!thumbnailReady[index]) {
                try {
                    setThumbnailFromDecodedImage(index, canvas);
                } catch (err) {
                    // An unavailable JPEG encoder should not block a page commit.
                }
            }
        } catch (err) {
            if (!job.cancelled) {
                if (thumb) failedThumbnails.add(index);
                else failed.add(index);
                if (target.includes(index) && !thumb) {
                    document.getElementById("reader-retry").hidden = false;
                    stats.lastError = String(err);
                }
            }
        } finally {
            if (jobs.get(index) === job) jobs.delete(index);
            pump();
        }
    }

    function pump() {
        if (!layout) return;
        const missing = target.filter((i) => !ready(i));
        if (missing.length) {
            missing.forEach((i) => {
                if (!failed.has(i) && !jobs.has(i) && jobs.size < (memory <= 2 ? 1 : 2)) run(i, false);
            });
            return;
        }
        if (committed !== generation) {
            scheduleCommit();
            return;
        }
        if (jobs.size) return;
        const needed = (i) => !ready(i) && !failed.has(i);
        if (layout.pageDisplay === 1) {
            const visible = Array.from(strip).find(needed);
            if (visible >= 0) return run(visible, false);
        }
        if (!seeking && bytes < budget * 0.8) {
            const warm = next.slice(0, getPrefetchAhead()).find(needed);
            if (warm >= 0) return run(warm, false);
        }
        if (document.getElementById("sidebar").classList.contains("open")) {
            const thumb = Array.from(thumbnails).find((i) =>
                !thumbnailReady[i] && !failed.has(i) && !failedThumbnails.has(i));
            if (thumb >= 0) run(thumb, true);
        }
    }

    stripObserver = window.IntersectionObserver && new IntersectionObserver((changes) => {
        changes.forEach((entry) => {
            const i = Number(entry.target.dataset.page);
            if (slots[i] !== entry.target) return;
            if (entry.isIntersecting) strip.add(i);
            else strip.delete(i);
        });
        prune();
        pump();
    }, {root: content, rootMargin: "100px"});

    const toc = document.getElementById("tocView");
    function visibleThumbs() {
        thumbnails.clear();
        const rect = toc.getBoundingClientRect();
        Array.from(toc.querySelectorAll("a[data-page]")).forEach((link) => {
            const r = link.getBoundingClientRect();
            if (r.bottom >= rect.top && r.top <= rect.bottom) thumbnails.add(Number(link.dataset.page) - 1);
        });
        pump();
    }

    let tocTimer;
    function refreshThumbs() {
        clearTimeout(tocTimer);
        tocTimer = setTimeout(visibleThumbs, 100);
    }
    toc.addEventListener("scroll", refreshThumbs);
    document.getElementById("slider").addEventListener("click", refreshThumbs);

    function request(fromScroll) {
        generation++;
        clearTimeout(seekTimer);
        seeking = displayed.length > 0 && displayed.every((i) => Math.abs(i - currentImage) > 2);
        scrolling = !!fromScroll;
        layout = snapshot();
        target = getSpreadIndices(currentImage);
        next = [];
        const last = target[target.length - 1];
        for (let i = last + 1; i <= last + getPrefetchAhead() && i < totalImages; i++) next.push(i);
        failed.clear();
        document.getElementById("reader-retry").hidden = true;
        jobs.forEach((job, i) => {
            if (job.thumb || job.key !== key(i) || (!target.includes(i) &&
                (!next.includes(i) || !target.every(ready) || seeking))) cancel(job);
        });
        prune();
        pump();
    }

    return {request};
}
