/* Keep the server's page links authoritative, including on history traversal. */
window.bookStream = function (options) {
    "use strict";
    const {pane, grid, initial, load, activate, account, status} = options;
    if (!initial || !grid.children.length || document.documentElement.dataset.continuous === "0") return;
    const phone = window.calibreDeviceType === "phone";
    const limit = phone ? 3 : 5;
    const events = new AbortController();
    const pages = [initial];
    let active = initial;
    let previous = pane.scrollTop;
    let request;
    let observer;
    let frame;
    let stopped;
    let lastAnchor;
    let width = grid.clientWidth;
    let failed;
    const zh = document.documentElement.lang.startsWith("zh");
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "stream-retry";
    retry.textContent = zh ? "載入失敗，重試" : "Retry loading books";
    const cards = () => Array.from(grid.children);
    const key = (node) => node.dataset.streamId || node.dataset.bookId;
    const top = (node) => node.getBoundingClientRect().top;
    const on = (target, type, callback) => target.addEventListener(type, callback, {signal: events.signal, passive: true});

    function stamp(page) {
        const first = page.cards[0];
        // A page boundary can fall mid-row. Keep that column when earlier pages leave the DOM.
        if (initial.origin) first.style.setProperty("--stream-leading", (page.number - initial.origin) * page.size);
        const start = ((page.number - 1) * page.size) + 1;
        first.dataset.boundary = (zh ? "第 " + page.number + " 頁" : "Page " + page.number) +
            " · " + start + "–" + (start + (page.anchors || page.cards).length - 1);
        grid.dataset.streamNext = pages.at(-1).next || "";
    }
    initial.cards = cards();
    stamp(initial);

    function anchor() {
        const line = top(pane) + (pane.clientHeight * 0.3);
        let low = 0;
        const items = active.anchors || active.cards;
        let high = items.length - 1;
        while (low < high) {
            const mid = Math.floor((low + high) / 2);
            if (items[mid].getBoundingClientRect().bottom > line) high = mid;
            else low = mid + 1;
        }
        const book = items[low];
        return {account, id: key(book), offset: top(book) - top(pane), page: active.number, origin: initial.origin};
    }
    function restore(saved) {
        if (!saved || saved.account !== account || saved.page !== active.number) return;
        const book = (active.anchors || active.cards).find((card) => key(card) === saved.id);
        if (book) pane.scrollTop += top(book) - top(pane) - saved.offset;
        previous = pane.scrollTop;
    }
    function cancel() {
        request?.abort();
        request = null;
        cancelAnimationFrame(frame);
        frame = null;
        status?.classList.remove("stream-busy");
    }
    function dispose(collapse = false) {
        events.abort();
        observer.disconnect();
        clearTimeout(stopped);
        cancel();
        retry.remove();
        const saved = anchor();
        for (const page of pages) {
            delete page.cards[0].dataset.boundary;
            if (collapse && page !== active) page.cards.forEach((card) => card.remove());
        }
        delete grid.dataset.streamNext;
        status?.classList.remove("stream-floating", "stream-away");
        if (collapse) restore(saved);
    }
    function select() {
        const line = top(pane) + (pane.clientHeight * 0.3);
        const page = pages.find((p) => p.cards.at(-1).getBoundingClientRect().bottom >
            line - (p.number === active.number ? 16 : 0)) || pages.at(-1);
        if (page === active) return;
        const url = new URL(page.url, location.href);
        if (url.origin !== location.origin) return;
        history.replaceState(history.state, "", url);
        active = page;
        activate(page);
    }
    async function extend(before) {
        const edge = before ? pages[0] : pages.at(-1);
        const url = before ? edge.prev : edge.next;
        if (!url || request || failed || document.hidden || !navigator.onLine ||
            document.querySelector("#comic-immersive[open]") || new URL(url, location.href).origin !== location.origin) return;
        const candidate = before ? pages.at(-1) : pages[0];
        const blocked = () => pages.length >= limit && ((candidate === active && pane.scrollHeight > pane.clientHeight) ||
            candidate.cards.some((c) => c.contains(document.activeElement)));
        if (blocked()) return;
        const controller = new AbortController();
        request = controller;
        status?.classList.add("stream-busy");
        try {
            const page = await load(url, controller.signal);
            if (controller.signal.aborted || !grid.isConnected || grid.hidden) return;
            const ids = new Set(cards().map(key));
            if (!page || page.number !== edge.number + (before ? -1 : 1) || page.total !== initial.total ||
                page.size !== initial.size || !page.cards.length ||
                page.cards.some((c) => !key(c) || ids.has(key(c)))) throw new Error("Book list changed");
            select();
            if (blocked()) return;
            const saved = anchor();
            retry.remove();
            if (pages.length >= limit) {
                const removed = before ? pages.pop() : pages.shift();
                removed.cards.forEach((c) => c.remove());
                removed.cards = removed.rows = removed.anchors = null;
            }
            if (before) {
                pages.unshift(page);
                grid.prepend(...page.cards);
            } else {
                pages.push(page);
                grid.append(...page.cards);
            }
            stamp(page);
            if (!active.cards) select();
            else restore(saved);
            lastAnchor = anchor();
            options.onExtend?.(before);
        } catch {
            if (controller.signal.aborted) return;
            failed = true;
            if (before) grid.before(retry);
            else grid.after(retry);
            retry.onclick = () => {
                failed = false;
                extend(before);
            };
        } finally {
            if (request === controller) {
                request = null;
                status?.classList.remove("stream-busy");
            }
        }
    }
    function scroll() {
        frame = null;
        if (!grid.isConnected || grid.hidden || !grid.offsetWidth || document.querySelector("#comic-immersive[open]")) return;
        // A narrower layout can clamp scrollTop before ResizeObserver restores the book.
        if (lastAnchor && width !== grid.clientWidth) return;
        const delta = pane.scrollTop - previous;
        previous = pane.scrollTop;
        if (delta || !lastAnchor) {
            select();
            lastAnchor = anchor();
        }
        const height = pane.clientHeight;
        const bounds = grid.getBoundingClientRect();
        const start = top(pane);
        if (status) {
            status.classList.toggle("stream-floating", bounds.top < start && bounds.bottom > start + height);
            status.classList.toggle("stream-away", delta > 0);
            clearTimeout(stopped);
            stopped = setTimeout(() => status.classList.remove("stream-away"), 200);
        }
        const threshold = height * (phone ? 1 : 1.5);
        if (delta > 0 && bounds.bottom - start - height < threshold) extend(false);
        if (delta < 0 && start - bounds.top < threshold) extend(true);
    }
    observer = new ResizeObserver(() => {
        if (!grid.offsetWidth || width === grid.clientWidth) return;
        requestAnimationFrame(() => {
            if (events.signal.aborted || !grid.clientWidth) return;
            width = grid.clientWidth;
            restore(lastAnchor);
        });
    });
    observer.observe(grid);
    on(pane, "scroll", () => {
        if (!frame) frame = requestAnimationFrame(scroll);
    });
    // A deep link or a short page can already be at either scroll limit.
    function atEdge(delta) {
        if (delta < 0 && pane.scrollTop <= 0) extend(true);
        if (delta > 0 && pane.scrollTop + pane.clientHeight >= pane.scrollHeight - 1) extend(false);
    }
    on(pane, "wheel", (e) => {
        if (!e.ctrlKey) atEdge(e.deltaY);
    });
    let touch;
    on(pane, "touchstart", (e) => {
        touch = e.touches[0].clientY;
    });
    on(pane, "touchmove", (e) => {
        const delta = touch - e.touches[0].clientY;
        if (e.touches.length === 1 && Math.abs(delta) > 24) {
            touch = NaN;
            atEdge(delta);
        }
    });
    on(window, "pagehide", cancel);
    on(document, "visibilitychange", () => {
        if (document.hidden) cancel();
    });
    on(document, "click", (e) => {
        if (e.target.closest("a[href]")) cancel();
    });
    on(window, "click", (e) => {
        if (e.defaultPrevented || !e.target.closest("a[href]:not([target],[download])")) return;
        history.replaceState({...history.state, bookAnchor: anchor()}, "");
    });
    on(window, "pageshow", (e) => {
        if (!e.persisted && performance.getEntriesByType("navigation")[0]?.type === "back_forward") {
            restore(history.state?.bookAnchor);
        }
    });
    return {dispose, anchor, restore, cancel, loading: (url) => !!request &&
        (pages[0].prev === url || pages.at(-1).next === url)};
};
