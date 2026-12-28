/* eslint-env es6 */
/* global comicRenderer, calibre, kthoom, settings, getSpreadIndices, currentImage, totalImages,
          kthoomRenderStats, imageFiles, thumbnailReady, setThumbnailFromDecodedImage,
          releaseImageFileData, renderThumbnailFromImageFile, onPageCommitted, isLikelyIOSWebKit */
/* exported createPageQueue, normalizeCacheMiB */

function normalizeCacheMiB(value) {
    return [128, 256, 512].includes(value) ? value : 0;
}

function isIPadReader() {
    return /iPad/.test(navigator.userAgent) ||
        (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

// An explicit cache budget overrides a missing or rounded deviceMemory hint.
// Canvas dimensions have their own safety checks, independent of queue capacity.
function readerCapacity(value) {
    if (!normalizeCacheMiB(value) && isIPadReader()) {
        return {budget: 128 * 1048576, parallel: 1, paired: false};
    }
    const memory = navigator.deviceMemory || (isLikelyIOSWebKit() ? 2 : 4);
    const mib = normalizeCacheMiB(value) || (memory <= 2 ? 64 : memory <= 4 ? 128 : memory <= 8 ? 192 : 256);
    return {
        budget: mib * 1048576,
        parallel: mib > 64 ? 2 : 1,
        paired: mib >= 192 && navigator.hardwareConcurrency >= 4
    };
}

/**
 * Each queue belongs to one opened archive snapshot. Cache entries never cross opens.
 * Requested pages and committed canvases are separate until a whole spread is ready.
 */
function createPageQueue(entries, slots) {
    "use strict";
    const stats = kthoomRenderStats;
    const content = document.getElementById("mainContent");
    const sidebar = document.getElementById("sidebar");
    const cache = new Map();
    const ipad = isIPadReader();
    const phone = !ipad && isLikelyIOSWebKit();
    // ZIP image bytes can fit when an additional decoded canvas cannot.
    // This map is private to this open archive and charged to the same budget.
    const originals = new Map();
    const skippedOriginals = new Set();
    stats.prefetchBuffered = 0;
    const jobs = new Map();
    const failed = new Set();
    const failedThumbnails = new Set();
    const thumbnails = new Set();
    const previews = new Map();
    const strip = new Set();
    let preference = settings.cacheMiB;
    let capacity = readerCapacity(preference);
    let budget = capacity.budget;
    stats.cacheBudget = budget;
    let generation = 0;
    let displayed = [];
    let target = [];
    let committed = -1;
    let layout;
    let next = [];
    let bytes = 0;
    let scheduled = false;
    let thumbnailScheduled = false;
    let bandwidth = 0;
    let slowReads = false;
    let streak = 0;
    let direction = 1;
    let lastTurn = null;
    let interval = 0;
    let pageCost = 0;
    let sourceBytes = 0;
    let outputBytes = 0;
    let outputKey;
    let workerReady = false;
    let tiledWorker = false;
    let warmOverrun = false;
    let reserved = 0;
    let scrolling = false;
    let resizePoint;
    let stripObserver;
    let seekTimer;
    let seeking = false;
    const history = new Set();

    function getPrefetchAhead() {
        let n = Math.min(20, Math.max(0, parseInt(settings.prefetch, 10)));
        if (!Number.isFinite(n)) n = 5;
        const net = navigator.connection;
        if (net && net.saveData) return 0;
        if (ipad) return n;
        const rate = Math.min(bandwidth || Infinity, (net && net.downlink) || Infinity);
        n = Math.min(n, rate < 1 ? 1 : rate < 5 ? 2 : rate < 20 ? 3 : 20);
        // Limit speculative work to roughly one reading interval. In fast bursts
        // concentrate on the next spread, keeping user/network limits absolute.
        const spread = settings.pageDisplay === 2 ? 2 : 1;
        if (interval && interval < 250) n = Math.min(n, spread * 2);
        if (pageCost) {
            const workMs = Math.min(800, Math.max(160, interval || 600));
            n = Math.min(n, Math.max(spread, Math.floor(workMs / pageCost)));
        }
        return n;
    }

    function trackTurn(previous) {
        if (!previous.length || previous.some((i) => target.includes(i))) return;
        const now = performance.now();
        const forward = previous[previous.length - 1] + 1 === target[0];
        const backward = target[target.length - 1] + 1 === previous[0];
        // Only adjacent navigation is evidence of intent. Book order is
        // independent of whether left or right advances the physical page.
        if (!forward && !backward) {
            direction = 1;
            lastTurn = null;
            interval = 0;
        } else {
            if (lastTurn !== null) {
                const ms = Math.max(1, now - lastTurn);
                interval = interval ? (interval * 0.5) + (ms * 0.5) : ms;
            }
            direction = backward ? -1 : 1;
            lastTurn = now;
        }
        stats.turnIntervalMs = interval;
    }

    function planAhead() {
        const limit = getPrefetchAhead();
        let i = direction > 0 ? target[target.length - 1] : target[0];
        next = [];
        for (i += direction; i >= 0 && i < totalImages && next.length < limit; i += direction) {
            next.push(i);
        }
        stats.prefetchDirection = direction;
        stats.prefetchWindow = seeking ? 0 : next.length;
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

    // An estimate, not the browser's actual allocation. Until the first render
    // assume an 8 MP source, then follow recent source and output dimensions.
    function estimate(index, thumb, adjacent = false) {
        const entry = entries[index];
        const archive = (entry.size_compressed || 0) + (entry.size_uncompressed || 0);
        const source = sourceBytes || (32 * 1048576);
        if (thumb) return archive + source + (160 * 256 * 4);
        const view = viewFor(index);
        const output = outputKey === key(index) ? outputBytes : view.width * view.height * 4;
        // Budget both the source bitmap and filter scratch, and both the
        // transferred result and the final display canvas.
        // drawTiled uses a 2048 x 768 region with a 64 px halo. Allow four
        // padded tiles for crop, scratch, readback and the WASM band.
        // The next scan may fit a non-tiled iPad canvas (up to 4096²).
        // Keep room for two such bitmaps before discounting any tile savings.
        const scratch = adjacent && tiledWorker && source > 64 * 1048576 ?
            Math.max(32 * 1048576, (128 * 1048576) - source) : source;
        return archive + source + (view.descreen ? scratch : 0) + (output * 2);
    }

    function occupied() {
        // On resize an old visible canvas can outlive its cache entry until commit.
        let total = bytes + reserved;
        displayed.forEach((i) => {
            const item = cache.get(i);
            if (!item || item.canvas !== slots[i]) total += slots[i].width * slots[i].height * 4;
        });
        return total;
    }

    function reserve(job, amount) {
        reserved += amount - (job.reservation || 0);
        job.reservation = amount;
        stats.inFlightBytes = reserved;
        stats.estimatedPeakBytes = Math.max(stats.estimatedPeakBytes || 0, occupied());
    }

    function observeRender(job, canvas) {
        const meta = canvas.__kthoomRender;
        if (!meta) return;
        const timing = meta.timing || {};
        const ms = timing.totalMs || ((timing.decodeMs || 0) + (timing.workerMs || 0));
        if (ms) pageCost = pageCost ? (pageCost * 0.75) + (ms * 0.25) : ms;
        stats.pageCostMs = pageCost;
        sourceBytes = Math.max((meta.naturalW || canvas.width) * (meta.naturalH || canvas.height) * 4,
            Math.floor(sourceBytes * 0.75));
        outputBytes = canvas.width * canvas.height * 4;
        outputKey = job.key;
        workerReady = meta.worker;
        tiledWorker = job.tiled && meta.worker;
        reserve(job, estimate(job.index, false, job.limit > budget));
        // Archive entries have no reliable dimensions before decoding. Stop
        // lending scratch for this book if a larger page exceeded the forecast.
        if (job.limit > budget && occupied() > job.limit) warmOverrun = true;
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

    function takeOriginal(index) {
        const data = originals.get(index);
        if (data) {
            originals.delete(index);
            bytes -= data.byteLength;
            stats.cacheBytes = bytes;
            stats.prefetchBuffered = originals.size;
        }
        return data;
    }

    function prune(extra = 0) {
        const activeStrip = layout.pageDisplay === 1;
        for (const i of originals.keys()) {
            if (!target.includes(i) && !next.includes(i)) takeOriginal(i);
        }
        const keep = new Set(target.concat(next, displayed));
        if (activeStrip) strip.forEach((i) => keep.add(i));
        const behind = direction > 0 ? target[0] - 1 : target[target.length - 1] + 1;
        if (behind >= 0 && behind < totalImages) {
            keep.add(behind);
            // Reversing one turn needs both halves. Never fetch a missing partner here.
            if (layout.pageDisplay === 2) {
                getSpreadIndices(behind).forEach((i) => {
                    if (history.has(i)) keep.add(i);
                });
            }
        }
        // Allow high-resolution spreads to use their share of larger budgets.
        // Only committed pages enter history. canWarm reclaims them before any
        // new prefetch would exceed the total budget.
        let spare = budget * 0.4;
        if (layout.pageDisplay !== 2) spare = Math.min(spare, 64 * 1048576);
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
            if (!keep.has(i) || !ready(i) || occupied() + extra > budget) evict(i);
        });
        // Only evict originals for retained bytes. A required decode may
        // temporarily exceed the soft budget. Evicting for its scratch space
        // would redownload the same window as soon as that decode completes.
        if (originals.size && bytes > budget) {
            for (const i of next.slice().reverse()) {
                if (bytes <= budget) break;
                takeOriginal(i);
            }
        }
    }

    function cancel(job) {
        job.cancelled = true;
        jobs.delete(job.index);
        if (job.controller) job.controller.abort();
        if (job.cancelWorker) job.cancelWorker();
        if (job.abortSR) job.abortSR();
        stats.prefetchStale++;
    }

    // Only discard committed history when the entire job will fit. For
    // prefetch, protect the lookahead too so we never reload it in a loop.
    function reclaimHistory(deficit, prefetch) {
        const victims = [];
        for (const i of history) {
            if (displayed.includes(i) || target.includes(i) || strip.has(i) ||
                (prefetch && next.includes(i)) || !cache.has(i)) continue;
            victims.push(i);
            deficit -= cache.get(i).bytes;
            if (deficit <= 0) {
                victims.forEach(evict);
                return true;
            }
        }
        return false;
    }

    function boundedZipEntry(entry) {
        return entry._raw && entry.size_uncompressed > 0 &&
            Math.max(entry.size_compressed, entry.size_uncompressed) <= 8 * 1048576;
    }

    // Allow transient scratch for one serial worker on a high-resolution iPad.
    // Only the immediately following page/spread may borrow it. Retained
    // canvases, original bytes and history still share the 128 MiB cache.
    function warmBudget(index) {
        if (!ipad || preference || budget !== 128 * 1048576 || !workerReady || warmOverrun ||
            !(navigator.hardwareConcurrency >= 4) || navigator.deviceMemory <= 2 || document.hidden ||
            layout.pageDisplay === 1 || layout.upscaleMode === "ai" || !boundedZipEntry(entries[index]) ||
            /\.svg$/i.test(entries[index].name) || layout.viewport * layout.height < 4 * 1048576 ||
            sourceBytes < 32 * 1048576 || outputKey !== key(index) ||
            !getSpreadIndices(next[0]).includes(index)) return budget;
        return 256 * 1048576;
    }

    function canWarm(index, limit = budget) {
        let deficit = occupied() + estimate(index, false, limit > budget) - limit;
        if (limit > budget) deficit = Math.max(deficit, occupied() + outputBytes - budget);
        if (deficit <= 0 || reclaimHistory(deficit, true)) return true;
        stats.budgetSkips = (stats.budgetSkips || 0) + 1;
        return false;
    }

    /** Read on demand, including an abortable server-backed RAR fallback. */
    function read(job) {
        const entry = entries[job.index];
        const buffered = originals.get(job.index);
        if (buffered) {
            // Thumbnails may borrow the same data, but must not consume it.
            if (!job.thumb) takeOriginal(job.index);
            return Promise.resolve(new kthoom.ImageFile({filename: entry.name, fileData: buffered}));
        }
        const saved = imageFiles[job.index];
        // A render releases its own handle. Keep the immutable Blob independent
        // of the canvas layout so rotation and resizing can reuse the same bytes.
        if (saved && saved.blob) return Promise.resolve(Object.assign({}, saved));
        const started = performance.now();
        return new Promise((resolve, reject) => {
            entry.readData((data, error) => {
                if (error || !data || job.cancelled) {
                    reject(error || new Error("Page unavailable"));
                    return;
                }
                try {
                    const ms = performance.now() - started;
                    if (phone && !job.thumb && entry._raw && data.byteLength === entry.size_uncompressed) {
                        // Include background reads so a recovered connection can turn buffering off.
                        const switchMode = slowReads ? ms <= 18 : ms >= 30;
                        streak = switchMode ? streak + 1 : 0;
                        if (streak === 2) {
                            slowReads = !slowReads;
                            streak = 0;
                        }
                    }
                    if (entry.size_compressed && ms >= 20) {
                        const mbps = entry.size_compressed * 8 / (ms * 1000);
                        bandwidth = bandwidth ? (bandwidth * 0.7) + (mbps * 0.3) : mbps;
                    }
                    resolve(entry.server || job.originalOnly ? data :
                        new kthoom.ImageFile({filename: entry.name, fileData: data}));
                } catch (err) {
                    reject(err);
                }
            }, job.controller && job.controller.signal, job.background ? "low" : "auto");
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
            }, Math.min(320, Math.max(100, pageCost)));
        }
        committed = generation;
        stats.displayed = displayed.slice();
        stats.commits++;
        stats.committedPage = currentImage;
        onPageCommitted(scrolling, resizePoint);
        prune();
        if (sidebar.classList.contains("open")) refreshThumbs();
    }

    function thumbnailFromCache(index) {
        const item = cache.get(index);
        if (!item || thumbnailReady[index] || failedThumbnails.has(index)) return;
        try {
            setThumbnailFromDecodedImage(index, item.canvas);
        } catch (err) {
            failedThumbnails.add(index);
        }
    }

    // Spread previews share the TOC's cached JPEGs and bounded decode queue.
    // Two candidates may both need the same page.
    function previewThumbnail(index, img) {
        if (!previews.has(index)) previews.set(index, []);
        previews.get(index).push(img);
        pump();
    }

    function clearPreviews() {
        for (const i of previews.keys()) {
            const job = jobs.get(i);
            if (job && job.thumb && !thumbnails.has(i)) cancel(job);
        }
        previews.clear();
    }

    // A visible cache miss can reuse an existing canvas. Encode at most one per frame.
    function scheduleThumbnails() {
        if (thumbnailScheduled) return;
        thumbnailScheduled = true;
        const ticket = generation;
        requestAnimationFrame(() => {
            thumbnailScheduled = false;
            if (committed !== generation) return;
            if (ticket !== generation) {
                scheduleThumbnails();
                return;
            }
            if (previews.size || sidebar.classList.contains("open")) {
                const visible = Array.from(previews.size ? previews.keys() : thumbnails).find((i) =>
                    cache.has(i) && !thumbnailReady[i] && !failedThumbnails.has(i));
                if (visible >= 0) thumbnailFromCache(visible);
                pump();
            }
        });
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

    async function run(index, thumb, originalOnly = false, limit = budget) {
        const job = {index, thumb, capacity, originalOnly, limit, view: viewFor(index), key: key(index),
            background: !thumb && !target.includes(index) && !strip.has(index),
            controller: window.AbortController ? new AbortController() : null};
        const amount = originalOnly ? entries[index].size_compressed + entries[index].size_uncompressed :
            estimate(index, thumb, limit > budget);
        if (occupied() + amount > limit) prune(amount);
        reserve(job, amount);
        jobs.set(index, job);
        try {
            const file = await read(job);
            if (originalOnly) {
                if (job.cancelled) return;
                reserve(job, 0);
                if (file.byteLength === entries[index].size_uncompressed && occupied() + file.byteLength <= budget) {
                    originals.set(index, file);
                    bytes += file.byteLength;
                    stats.cacheBytes = bytes;
                    stats.prefetchBuffered = originals.size;
                } else {
                    skippedOriginals.add(index);
                }
                return;
            }
            if (job.cancelled) {
                releaseImageFileData(file);
                return;
            }
            if (thumb) {
                await new Promise((resolve) => renderThumbnailFromImageFile(file, index, resolve,
                    () => !job.cancelled && (previews.has(index) ||
                        (thumbnails.has(index) && sidebar.classList.contains("open")))));
                if (!job.cancelled && !thumbnailReady[index]) failedThumbnails.add(index);
                return;
            }
            const blob = file.blob;
            const canvas = await comicRenderer.render(job, file);
            if (job.cancelled || job.key !== key(index)) {
                release(canvas);
                return;
            }
            observeRender(job, canvas);
            reserve(job, 0);
            const foreground = target.includes(index);
            let cost = canvas.width * canvas.height * 4;
            if (!foreground && occupied() + cost > budget && !strip.has(index)) {
                failed.add(index);
                release(canvas);
                return;
            }
            evict(index);
            const saved = {filename: file.filename};
            if (blob && blob.size <= 4 * 1048576 && occupied() + cost + blob.size <= budget) {
                saved.blob = blob;
                saved.mimeType = file.mimeType;
                cost += blob.size;
            }
            cache.set(index, {key: job.key, canvas, bytes: cost});
            bytes += cost;
            stats.cacheBytes = bytes;
            imageFiles[index] = saved;
            if (!foreground) {
                stats.prefetchPrepared++;
                canvas.prefetched = true;
                if (layout.pageDisplay === 1 && committed === generation) install(index);
            }
        } catch (err) {
            if (!job.cancelled) {
                if (originalOnly) {
                    skippedOriginals.add(index);
                    return;
                }
                // Retry once at the minimum budget for this book. Do not persist
                // a transient allocation failure as the user's preference.
                if (!thumb && err.name === "CanvasAllocationError" && budget > 64 * 1048576) {
                    capacity = {budget: 64 * 1048576, parallel: 1, paired: false};
                    budget = stats.cacheBudget = capacity.budget;
                    jobs.forEach(cancel);
                    prune();
                    return;
                }
                if (thumb) failedThumbnails.add(index);
                else failed.add(index);
                if (target.includes(index) && !thumb) {
                    document.getElementById("reader-retry").hidden = false;
                    stats.lastError = String(err);
                }
            }
        } finally {
            // Keep cancelled decodes charged until their async work settles.
            reserve(job, 0);
            if (jobs.get(index) === job) jobs.delete(index);
            pump();
        }
    }

    function pump() {
        if (!layout) return;
        if (previews.size) {
            for (const [i, images] of previews) {
                if (thumbnailReady[i]) {
                    const src = document.getElementById("thumbnails").children[i].querySelector("img").src;
                    for (const img of images) img.src = src;
                }
                if (thumbnailReady[i] || failedThumbnails.has(i) || failed.has(i)) previews.delete(i);
            }
        }
        const missing = target.filter((i) => !ready(i));
        if (missing.length) {
            missing.forEach((i) => {
                if (failed.has(i) || jobs.has(i)) return;
                // Always permit one required job, even if an oversized page
                // cannot fit the soft budget. Serialize the rest under pressure.
                if (jobs.size) {
                    if (capacity.parallel === 1) return;
                    const deficit = occupied() + estimate(i, false) - budget;
                    if (deficit > 0) {
                        // Only the second half of a cold seek may trade history for overlap.
                        const coldPair = seeking && capacity.paired && layout.pageDisplay === 2 &&
                            layout.upscaleMode !== "ai" && missing.length === 2 &&
                            jobs.size === 1 && missing.some((index) => jobs.has(index));
                        if (!coldPair || !reclaimHistory(deficit, false)) return;
                    }
                }
                run(i, false);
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
        planAhead();
        if (!seeking && !reserved) {
            const warm = next.find(needed);
            const limit = warm >= 0 ? warmBudget(warm) : budget;
            if (warm >= 0 && canWarm(warm, limit)) {
                run(warm, false, false, limit);
                // Overlap reads and decode only within the same upcoming spread.
                // The first job has reserved its full cost before testing the second.
                if (layout.pageDisplay === 2 && capacity.parallel > 1 && layout.upscaleMode !== "ai" &&
                    (!bandwidth || bandwidth >= 5)) {
                    const partner = warm + direction;
                    if (next.includes(partner) && getSpreadIndices(warm).includes(partner) &&
                        needed(partner) && canWarm(partner)) run(partner, false);
                }
                return;
            }
        }
        if (previews.size || sidebar.classList.contains("open")) {
            const thumb = Array.from(previews.size ? previews.keys() : thumbnails).find((i) =>
                !thumbnailReady[i] && !failed.has(i) && !failedThumbnails.has(i));
            if (thumb >= 0) {
                if (cache.has(thumb)) scheduleThumbnails();
                else run(thumb, true);
                return;
            }
        }
        const bufferAdjacent = phone && slowReads && !preference && budget === 64 * 1048576 &&
            layout.pageDisplay === 0 && !originals.size;
        if ((ipad || bufferAdjacent) && !seeking && !reserved && !document.hidden) {
            // Only stream bounded ZIP entries. Never start a full-archive fallback
            // or evict a visible canvas just to fill the remaining page window.
            const i = (ipad ? next : next.slice(0, 1)).find((index) => {
                const entry = entries[index];
                return needed(index) && !originals.has(index) && !skippedOriginals.has(index) &&
                    boundedZipEntry(entry) && !imageFiles[index]?.blob &&
                    occupied() + entry.size_compressed + entry.size_uncompressed <= budget;
            });
            if (i >= 0) run(i, false, true);
        }
    }

    stripObserver = window.IntersectionObserver && new IntersectionObserver((changes) => {
        changes.forEach((entry) => {
            const i = Number(entry.target.dataset.page);
            if (slots[i] !== entry.target) return;
            if (entry.isIntersecting) strip.add(i);
            else strip.delete(i);
        });
        if (layout && layout.pageDisplay === 1 && Array.from(strip).some((i) => !ready(i) && !failed.has(i))) {
            jobs.forEach((job, i) => {
                if (!target.includes(i) && (job.thumb || !strip.has(i))) cancel(job);
            });
        }
        prune();
        pump();
    }, {root: content, rootMargin: "100px"});

    const toc = document.getElementById("tocView");
    let indexPromise;
    let tocGeneration = 0;
    let tocTimer;

    async function thumbnailIndex() {
        if (!calibre.readerThumbsUrl || !window.AbortController || !entries.some((entry) => entry.name)) return null;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 4000);
        try {
            const response = await fetch(calibre.readerThumbsUrl, {signal: controller.signal});
            if (response.status !== 200) return null;
            const {names, revision} = await response.json();
            // Browser and server sort and filter archive members differently.
            const pages = new Map();
            names.forEach((name, i) => pages.set(name, i + 1));
            return {pages, revision};
        } catch (err) {
            return null;
        } finally {
            clearTimeout(timeout);
        }
    }

    function getThumbnailIndex() {
        if (!indexPromise) indexPromise = thumbnailIndex();
        return indexPromise;
    }

    // Both the TOC and seek previews must use the archive member name, not
    // the browser's ordinal. Never decode a full page for a seek preview.
    function thumbnailUrl(index, i) {
        const name = entries[i].name;
        if (!index || !index.pages.has(name)) return null;
        const url = new URL(calibre.readerThumbsUrl, location.href);
        url.searchParams.set("page", index.pages.get(name));
        url.searchParams.set("v", index.revision);
        return url.href;
    }

    async function visibleThumbs() {
        const ticket = tocGeneration;
        if (!sidebar.classList.contains("open") || !toc.clientHeight) return;
        const index = await getThumbnailIndex();
        if (ticket !== tocGeneration || !sidebar.classList.contains("open")) return;
        const rect = toc.getBoundingClientRect();
        const visible = Array.from(toc.querySelectorAll("a[data-page]")).filter((link) => {
            const r = link.getBoundingClientRect();
            return r.bottom > rect.top && r.top < rect.bottom;
        });
        visible.forEach((link) => {
            const i = Number(link.dataset.page) - 1;
            const img = link.querySelector("img");
            if (thumbnailReady[i] || img.hasAttribute("src")) return;
            const url = thumbnailUrl(index, i);
            if (!url) {
                thumbnails.add(i);
                return;
            }
            img.onload = () => {
                img.onload = img.onerror = null;
                thumbnailReady[i] = true;
            };
            img.onerror = () => {
                img.onload = img.onerror = null;
                img.removeAttribute("src");
                index.pages.delete(entries[i].name);
                if (ticket === tocGeneration && sidebar.classList.contains("open")) {
                    thumbnails.add(i);
                    pump();
                } else {
                    refreshThumbs();
                }
            };
            img.src = url;
        });
        pump();
    }

    let tocTop;
    function refreshThumbs(fromScroll = false) {
        // Positioning the active page queues a scroll event after this refresh.
        // Don't let it cancel the immediate work for the same viewport.
        if (fromScroll && tocTop === toc.scrollTop) return;
        tocTop = toc.scrollTop;
        tocGeneration++;
        thumbnails.clear();
        clearTimeout(tocTimer);
        jobs.forEach((job) => {
            if (job.thumb) cancel(job);
        });
        if (!sidebar.classList.contains("open")) return;
        if (fromScroll) tocTimer = setTimeout(visibleThumbs, 100);
        else visibleThumbs();
    }
    toc.addEventListener("scroll", () => refreshThumbs(true));

    function request(fromScroll, point) {
        generation++;
        if (preference !== settings.cacheMiB) {
            preference = settings.cacheMiB;
            capacity = readerCapacity(preference);
            budget = stats.cacheBudget = capacity.budget;
            jobs.forEach(cancel);
        }
        clearTimeout(seekTimer);
        seeking = displayed.length > 0 && displayed.every((i) => Math.abs(i - currentImage) > 2);
        scrolling = !!fromScroll;
        resizePoint = point;
        layout = snapshot();
        const previous = target;
        target = getSpreadIndices(currentImage);
        trackTurn(previous);
        planAhead();
        failed.clear();
        skippedOriginals.clear();
        document.getElementById("reader-retry").hidden = true;
        jobs.forEach((job, i) => {
            if (job.thumb || job.key !== key(i) || (!target.includes(i) &&
                (!next.includes(i) || !target.every(ready) || seeking))) cancel(job);
        });
        prune();
        pump();
    }

    // Late scroll events from the old viewport must not replace a pending
    // explicit seek. Native flings and scrolling away from failures still work.
    function pendingJump() {
        return !scrolling && committed !== generation && !target.some((i) => failed.has(i));
    }

    return {request, pendingJump, refreshThumbs, getThumbnailIndex, thumbnailUrl, previewThumbnail, clearPreviews};
}
