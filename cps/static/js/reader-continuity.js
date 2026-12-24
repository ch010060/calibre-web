/* global calibre, totalImages, readerProgress, requestReaderExit, readerAtEnd, currentSpreadIncludesLastPage,
          immersiveReaderHost, getElem, settings, toggleReaderControls */
/* Only a deliberate forward action past the bottom can open the end panel. */
(function () {
    "use strict";
    const id = Number(calibre.bookId);
    const source = window.CalibreReadingSource;
    const order = source?.current(id);
    const bar = getElem("reader-books");
    const zh = getElem("reader-end").dataset.zh === "1";
    const previous = getElem("reader-previous-book");
    const next = getElem("reader-next-book");
    const openPanel = getElem("reader-end-open");
    let active;

    function stop() {
        active?.abort();
        active = null;
        calibre.endPanelActivity?.(false);
    }

    function cancel() {
        if (!active) return;
        window.readerEnd.close();
        stop();
    }

    // Never reuse title, visibility or format information from another visit.
    async function resolve(signal) {
        const items = [];
        if (!order) return items;
        for (let offset = 0; offset < order.ids.length; offset += 150) {
            const url = new URL(calibre.readingListUrl, location.href);
            url.searchParams.set("account", calibre.readerPreferences.account);
            url.searchParams.set("ids", order.ids.slice(offset, offset + 150).join(","));
            const target = order.ids[order.index + 1];
            if (target && settings.prefetch) url.searchParams.set("next", target);
            const response = await fetch(url, {signal, cache: "no-store", redirect: "error"});
            if (!response.ok) throw Error();
            items.push(...(await response.json()).items);
        }
        if (!items.some((book) => book.id === id)) throw Error();
        return items;
    }

    function read(book) {
        stop();
        source.select(book.id);
        const url = new URL(book.read, location.href);
        if (order?.collection) url.searchParams.set("source", "collection");
        if (!immersiveReaderHost()?.continueReading(window, url.href, book.gallery)) {
            location.replace(url.href);
        }
    }

    async function open(mode) {
        if (active || !window.readerEnd) return;
        const controller = active = new AbortController();
        const timer = setTimeout(() => controller.abort(), 5000);
        let items = [];
        let unavailable = false;
        try {
            items = await resolve(controller.signal);
        } catch {
            unavailable = true;
        } finally {
            clearTimeout(timer);
        }
        if (controller !== active) return;
        active = null;
        // A dwell timer can queue a final coverage update during list lookup.
        const show = (finished) => present(mode, items, unavailable, finished);
        if (readerProgress) readerProgress.exit(show);
        else show(false);
    }

    async function present(mode, items, unavailable, finished) {
        if (document.hidden || !readerAtEnd() || !getElem("progress-sync").hidden ||
                getElem("settings-modal").classList.contains("md-show")) {
            return;
        }
        active = new AbortController();
        const signal = active.signal;
        const index = items.findIndex((book) => book.id === id);
        const following = items[index + 1];
        const target = mode === 3 ? following : mode === "previous" && items[index - 1];
        if (target) {
            read(target);
            return;
        }
        const current = {id, title: calibre.bookTitle, page: totalImages, pages: totalImages};
        const gallery = items[index]?.gallery || getElem("closeTab").href;
        toggleReaderControls(false);
        window.readerEnd.open({
            current, items, index, finished, synced: !!readerProgress, unavailable,
            source: order?.label, paginated: order?.paginated,
            read, close: stop,
            backLabel: zh ? "返回原清單" : "Back to list",
            back: order && (() => {
                stop();
                source.back();
            }),
            more: !unavailable && order?.hasMore && (() => {
                stop();
                source.more();
            }),
            gallery() {
                stop();
                if (!source?.gallery(gallery)) location.replace(gallery);
            },
            settings() {
                stop();
                getElem("setting").click();
                const input = document.querySelector("#reader-end-actions input:checked");
                input?.focus();
                input?.scrollIntoView({block: "center"});
            }
        });
        calibre.endPanelActivity?.(true);
        if (following?.warm && window.ComicPrefetch && settings.prefetch > 0) {
            window.readerEnd.setWarm("pending");
            const ready = await window.ComicPrefetch.next(following.warm, signal);
            if (!signal.aborted) window.readerEnd.setWarm(ready ? "ready" : "off");
        }
    }

    previous.hidden = !order || order.index < 1;
    next.hidden = !order || order.index + 1 >= order.ids.length;
    previous.onclick = () => requestReaderExit("previous");
    next.onclick = () => requestReaderExit(3);
    openPanel.onclick = () => requestReaderExit(2);
    function commit() {
        bar.hidden = !readerAtEnd();
        if (bar.hidden) cancel();
    }
    getElem("mainContent").addEventListener("scroll", () => {
        if (!bar.hidden || currentSpreadIncludesLastPage()) commit();
    }, {passive: true});
    window.addEventListener("pagehide", cancel);
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) cancel();
    });
    window.readerContinuity = {open, commit};
}());
