/* Short-lived, single-batch transfer from a gallery or finish panel to the CBZ reader. */
(function () {
    "use strict";
    const key = "comic-warm-v1";
    const mib = 1048576;
    const lifetime = 75000;

    // One bounded batch per origin. Transactions from an older tab cannot
    // append to a newer batch. Only this tab holds its matching receipt.
    function batch(token, action, page, data) {
        return new Promise((resolve, reject) => {
            const open = indexedDB.open(key, 1);
            open.onupgradeneeded = () => open.result.createObjectStore("pages");
            open.onerror = open.onblocked = () => reject(new Error("Storage unavailable"));
            open.onsuccess = () => {
                const db = open.result;
                const tx = db.transaction("pages", "readwrite");
                db.close();
                const store = tx.objectStore("pages");
                let result;
                tx.onabort = () => reject(tx.error);
                tx.oncomplete = () => resolve(result);
                if (action === "begin") {
                    store.clear();
                    store.put(token, 0);
                    return;
                }
                const owner = store.get(0);
                owner.onsuccess = () => {
                    if (owner.result !== token) return;
                    if (action === "expire") {
                        store.clear();
                    } else if (action === "save") {
                        store.put(data, page);
                        result = true;
                    } else {
                        const read = store.get(page);
                        read.onsuccess = () => {
                            result = read.result;
                            store.delete(page);
                        };
                    }
                };
            };
        });
    }

    function expire(receipt) {
        setTimeout(() => batch(receipt.token, "expire").catch(() => {}), Math.max(0, receipt.expires - Date.now()));
    }

    function take(receipt, item) {
        return new Promise((resolve) => {
            // A slow or unavailable database must never stall the reader.
            const timeout = setTimeout(resolve, 65);
            batch(receipt.token, "take", item.page).then(resolve, () => resolve()).finally(() => clearTimeout(timeout));
        });
    }

    function pageUrl(first, page, account, revision) {
        const url = new URL(first, location.href);
        url.pathname = url.pathname.replace(/\/1$/, "/" + page);
        url.searchParams.set("warm", revision);
        url.searchParams.set("account", account);
        return url;
    }

    // The reader still opens and sorts the current ZIP. A server-side gallery
    // index and the reader's index can disagree, so verify the entry itself.
    function attach(entries, reader) {
        const profile = reader.readerPreferences;
        if (!profile || !reader.archiveRevision || profile.settings?.prefetch === 0) return;
        let receipt;
        try {
            receipt = JSON.parse(sessionStorage.getItem(key));
        } catch {
            return;
        }
        if (!receipt || typeof receipt.token !== "string" || !receipt.token || !Number.isFinite(receipt.expires)) return;
        const discard = () => batch(receipt.token, "expire").catch(() => {});
        if (receipt.account !== profile.account || receipt.book !== reader.bookId ||
            receipt.revision !== reader.archiveRevision || !Array.isArray(receipt.pages) ||
            receipt.expires <= Date.now() || receipt.expires > Date.now() + lifetime) {
            discard();
            return;
        }
        window.addEventListener("pagehide", discard, {once: true});
        expire(receipt);
        // Punctuation can sort differently in Intl.Collator and the server.
        // A local header offset identifies the entry within the same revision.
        const byOffset = new Map(entries.slice(0, 20).map((entry) => [entry._raw?.relOffLocalHdr, entry]));
        for (const item of receipt.pages.slice(0, 20)) {
            if (!Number.isInteger(item?.page) || !Number.isInteger(item.crc) || item.page < 1 || item.page > 20) continue;
            const entry = Number.isSafeInteger(item.offset) ? byOffset.get(item.offset) : entries[item.page - 1];
            if (!entry || entry._raw?.crc32 !== item.crc || entry.size_uncompressed !== item.bytes) continue;
            const original = entry.readData;
            entry.readData = function(cb, signal, priority) {
                entry.readData = original;
                if (signal?.aborted || Date.now() >= receipt.expires) return original(cb, signal, priority);
                take(receipt, item).then((data) => {
                    if (signal?.aborted) cb(null, signal.reason);
                    else if (data?.crc === item.crc && data.bytes?.byteLength === item.bytes) cb(data.bytes, null);
                    else original(cb, signal, priority);
                });
            };
        }
    }
    async function warm({account, count, original, revision, book}, signal, cards) {
        const connection = navigator.connection;
        const ipad = /iPad/.test(navigator.userAgent) ||
            (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
        const rate = connection?.downlink || Infinity;
        const limit = Math.min(count, ipad ? 20 : rate < 1 ? 1 : rate < 5 ? 2 : rate < 20 ? 3 : 20);
        if (!limit || connection?.saveData || (!ipad && /^(slow-2g|2g|3g)$/.test(connection?.effectiveType)) ||
            signal.aborted || !navigator.onLine || document.hidden) return false;
        // The iPad window is stored one original at a time, not as decoded canvases.
        let remaining = (ipad ? limit * 8 : 16) * mib;
        const token = crypto.getRandomValues(new Uint32Array(4)).join("-");
        const receipt = {token, account, book, revision, expires: Date.now() + lifetime, pages: []};
        // Do not spend bandwidth when a private browser blocks tab storage.
        sessionStorage.setItem(key, JSON.stringify(receipt));
        await batch(token, "begin");
        expire(receipt);
        for (let page = 1; page <= limit; page++) {
            if (signal.aborted || connection?.saveData || document.hidden || !navigator.onLine ||
                (cards && (!cards[page - 1]?.isConnected || cards[page - 1].dataset.page !== String(page))) ||
                Date.now() >= receipt.expires || !remaining) return false;
            const url = pageUrl(original, page, account, revision);
            url.searchParams.set("remaining", remaining);
            const response = await fetch(url, {
                priority: "low", signal, redirect: "error", mode: "same-origin"
            });
            if (response.status === 204 && ipad) continue;
            if (response.status !== 200 || !response.headers.has("X-Comic-CRC32")) return false;
            const bytes = await response.arrayBuffer();
            const crc = Number(response.headers.get("X-Comic-CRC32"));
            const offset = response.headers.has("X-Comic-Offset") ? Number(response.headers.get("X-Comic-Offset")) : null;
            if (!bytes.byteLength || bytes.byteLength > remaining || signal.aborted ||
                !await batch(token, "save", page, {bytes, crc}) || signal.aborted) return false;
            remaining -= bytes.byteLength;
            receipt.pages.push({page, bytes: bytes.byteLength, crc, offset});
            sessionStorage.setItem(key, JSON.stringify(receipt));
        }
        return receipt.pages.length === limit;
    }

    async function next(plan, signal) {
        if (!plan || !signal || signal.aborted || document.hidden ||
            plan.account !== window.calibre?.readerPreferences?.account) return false;
        const controller = new AbortController();
        const cancel = () => controller.abort();
        const hidden = () => { if (document.hidden) cancel(); };
        signal.addEventListener("abort", cancel);
        window.addEventListener("pagehide", cancel);
        document.addEventListener("visibilitychange", hidden);
        try {
            // Give the finish panel and its cover priority. A quick tap just opens the reader.
            await new Promise((resolve) => setTimeout(resolve, 150));
            return await warm(plan, controller.signal);
        } catch {
            return false;
        } finally {
            signal.removeEventListener("abort", cancel);
            window.removeEventListener("pagehide", cancel);
            document.removeEventListener("visibilitychange", hidden);
        }
    }
    window.ComicPrefetch = {attach, next};

    const script = document.currentScript;
    if (!script?.dataset.gallery) return;
    const grid = document.getElementById("thumbs-grid");
    if (!grid || !document.body.matches("body.book.blur") || grid.closest("#bookDetailsModal")) return;
    const {account, count} = JSON.parse(script.dataset.gallery);
    if (!count) return;
    const {original, revision} = script.dataset;
    const book = grid.dataset.bookId;
    const controller = new AbortController();
    const signal = controller.signal;
    const cancel = () => controller.abort();
    window.addEventListener("pagehide", cancel, {once: true});
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) cancel();
    });
    document.addEventListener("click", (event) => {
        if (event.target.closest("a[href], #thumbs-prev, #thumbs-next, #favorite-pages")) cancel();
    }, true);

    // Wait for the gallery itself, including lazy first-screen thumbnails.
    // If the count is pending or an image is unusually slow, skip this visit.
    window.addEventListener("load", () => {
        const deadline = performance.now() + 4000;
        function ready() {
            if (signal.aborted || document.hidden || performance.now() > deadline) return;
            // Later rows have a separate, bounded queue. Waiting for those
            // requests would make reader warm-up depend on gallery density.
            // The initial slots exist even when all of them are below the fold.
            // Count visible ones still waiting for the observer to assign src.
            const images = grid.querySelectorAll(".thumb-col:not([data-index]) img, img:not([data-thumbnail])");
            if (!images.length || Array.from(images).some((image) => {
                if (image.complete && image.hasAttribute("src")) return false;
                const rect = image.getBoundingClientRect();
                return rect.top < innerHeight && rect.bottom > 0;
            })) {
                setTimeout(ready, 100);
                return;
            }
            const start = () => {
                if (grid.getAttribute("aria-busy")) return;
                const cards = grid.querySelectorAll("a[data-page]");
                if (cards[0]?.dataset.page !== "1") return;
                warm({account, count, original, revision, book}, signal, cards).catch(() => {});
            };
            if (window.requestIdleCallback) window.requestIdleCallback(start);
            else setTimeout(start, 120);
        }
        setTimeout(ready, 150);
    }, {once: true});
}());
