/* eslint-env es6 */
/* Keep the order of this view, including local filters and partial navigation. */
(function () {
    "use strict";
    const account = document.currentScript.dataset.account;
    if (!account || account === "0") return;
    const key = "comic-source-launch";
    const host = window.frameElement && window.parent.CalibreImmersive;
    const embedded = host?.owns?.(window);
    const path = /\/(book|read)\/(\d+)(?:\/cb[zrt])?\/?$/i;
    const visit = location.pathname.match(path);
    const stack = embedded ? window.parent : window;
    let source;

    function matches(data) {
        return visit && data?.account === account && data.id === Number(visit[2]) &&
            data.view === visit[1] && Array.isArray(data.ids) && data.ids.length <= 1000 &&
            data.ids.includes(data.id) && data.ids.every((id) => Number.isSafeInteger(id) && id > 0) &&
            Number.isSafeInteger(data.depth) && data.depth > 0;
    }

    // Pass one launch to the next document, not a per-book global. A bookmark
    // opened later must not resurrect an unrelated search for the same book.
    try {
        const launch = JSON.parse(sessionStorage.getItem(key));
        if (launch) sessionStorage.removeItem(key);
        if (matches(launch) && (embedded || launch.from === document.referrer)) {
            source = launch;
            delete source.from;
            stack.history.replaceState({...stack.history.state, readingSource: source}, "");
        } else if (matches(stack.history.state?.readingSource)) {
            source = stack.history.state.readingSource;
        }
    } catch {
        // Navigation still works without session storage.
    }

    function send(data, view, id, depth) {
        try {
            sessionStorage.setItem(key, JSON.stringify({...data, account, view, id, depth,
                from: location.href.split("#")[0]}));
        } catch {
            // This tab may have storage disabled or full.
        }
    }

    function capture(link, id) {
        const collection = link.closest("[data-reading-order]");
        if (collection) {
            const ids = collection.dataset.readingOrder.split(",").map(Number);
            if (!ids.includes(id) || ids.length > 1000) return;
            const next = collection.querySelector("a[rel=next]");
            return {ids, label: collection.dataset.sourceLabel, collection: !collection.hasAttribute("data-gallery-list"),
                paginated: !!next || collection.hasAttribute("data-partial"),
                next: next?.origin === location.origin ? next.href : null, entry: stack.navigation?.currentEntry?.key};
        }
        const shelf = link.closest(".ph-shelf, .ph-timeline");
        if (!shelf && !link.closest("#row-grid, #row-list, #library-preview, #bookDetailsModal")) return;
        const root = shelf || document.getElementById("row-grid");
        if (!root) return;
        const cards = root.querySelectorAll(shelf ? "article:not([hidden])" : "[data-comic-gallery][data-book-id]:not([hidden])");
        const books = new Set();
        for (const card of cards) {
            const value = card.dataset.bookId || card.dataset.book ||
                card.querySelector("a.ph-thumb")?.pathname.match(path)?.[2];
            if (Number(value) > 0) books.add(Number(value));
        }
        if (!books.has(id)) return;
        const ids = [...books];
        const start = Math.max(0, Math.min(ids.indexOf(id) - 499, ids.length - 1000));
        const pager = !shelf && document.querySelector(".library-pager, .pagination");
        const next = root.hasAttribute("data-stream-next") ?
            (root.dataset.streamNext && new URL(root.dataset.streamNext, location.href)) :
            pager && pager.querySelector("a[rel=next], .page-list:not(.disabled) a.next");
        const label = shelf ? shelf.getAttribute("aria-label") || document.querySelector(".ph-top h1")?.textContent :
            document.querySelector(".library-title h2, .manual-shelf > h2, .filterheader h2")?.textContent;
        return {
            ids: ids.slice(start, start + 1000), label: label?.trim() || "",
            paginated: !!pager || ids.length > 1000, next: next?.origin === location.origin ? next.href : null,
            entry: window.navigation?.currentEntry?.key
        };
    }

    document.addEventListener("click", (event) => {
        const link = event.target.closest("a[href]");
        if (!link || event.defaultPrevented || event.button || event.ctrlKey || event.altKey ||
            event.metaKey || event.shiftKey || link.origin !== location.origin || link.hasAttribute("download") ||
            (link.target && link.target !== "_self")) return;
        if (link.closest(".gh-active #thumbs-grid")) return;
        const match = link.pathname.match(path);
        if (!match) return;
        const id = Number(match[2]);
        // An earlier click may have been handled by a modal or cancelled.
        // Do not let a later unrelated link consume that pending launch.
        try {
            sessionStorage.removeItem(key);
        } catch {
            return;
        }
        if (link.hasAttribute("data-hub-book") && match[1] === "book") {
            const group = link.closest("[data-gallery-list]");
            const data = group ? capture(link, id) : source;
            if (data?.ids.includes(id)) send(data, "book", id, group ? 1 : data.depth + 1);
        } else if (source?.id === id && match[1] === "read") {
            send(source, "read", id, source.depth + 1);
        } else if (!visit) {
            const data = capture(link, id);
            if (data) send(data, match[1], id, 1);
        }
    }, true);

    window.CalibreReadingSource = {
        current(bookId) {
            if (!source || source.id !== Number(bookId)) return null;
            const {ids, label, paginated, next} = source;
            const order = {ids, index: ids.indexOf(source.id), label, paginated, hasMore: !!next};
            if (source.collection) order.collection = true;
            return order;
        },
        select(bookId) {
            if (source?.ids.includes(Number(bookId))) send(source, "read", Number(bookId), source.depth);
        },
        rememberGallery(traversing) {
            if (source) send(source, "book", source.id, traversing ? source.depth - 1 : source.depth);
        },
        gallery(url) {
            if (embedded) return host.openGallery(window, url);
            this.rememberGallery(false);
            return false;
        },
        back() {
            if (!source) return;
            const target = embedded ? window.parent : window;
            const nav = target.navigation;
            const entry = source.entry && nav?.entries().find((item) => item.key === source.entry);
            if (entry && entry.index < nav.currentEntry.index) target.history.go(entry.index - nav.currentEntry.index);
            else if (!source.entry && target.history.length > source.depth) target.history.go(-source.depth);
        },
        more() {
            if (!source?.next) return;
            const url = new URL(source.next);
            if (url.origin === location.origin) (embedded ? window.parent : window).location.assign(url.href);
        }
    };
}());
