/* eslint-env es2021 */
/* The dark theme scrolls its content pane. A browser back traversal may
   restore the window only, and WebKit can drop writes during pagehide. */
(function () {
    "use strict";
    const root = document.getElementById("similar-books");
    const pane = root.closest(".col-sm-10");
    if (!pane) return;
    const account = root.dataset.account;
    const key = "similar-return";
    const path = location.pathname + location.search;
    root.addEventListener("click", (event) => {
        const link = event.target.closest("a[href]");
        if (!link || event.defaultPrevented || event.button || event.ctrlKey ||
            event.altKey || event.shiftKey || event.metaKey) return;
        const anchor = {
            account, path, time: Date.now(), book: link.dataset.bookId, scroll: pane.scrollTop,
            offset: link.getBoundingClientRect().top - pane.getBoundingClientRect().top
        };
        try {
            history.replaceState({...history.state, similarAnchor: anchor}, "");
        } catch {
            // Keep the native navigation even when history is unavailable.
        }
        // WebKit can lose history.state when leaving a second gallery via
        // history.go(-2). Save just the last launch, not a history of searches.
        if (anchor.book) {
            try {
                sessionStorage.setItem(key, JSON.stringify(anchor));
            } catch {
                // Storage is optional.
            }
        }
    });
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) {
            // Recheck account and book visibility before reusing private results.
            location.reload();
            return;
        }
        let anchor = history.state?.similarAnchor;
        try {
            const saved = JSON.parse(sessionStorage.getItem(key));
            if (saved) sessionStorage.removeItem(key);
            if (!anchor && performance.getEntriesByType("navigation")[0]?.type === "back_forward" &&
                saved?.time > Date.now() - 3600000) anchor = saved;
        } catch {
            // A valid history state is still usable without storage.
        }
        if (anchor?.account !== account || anchor.path !== path) return;
        const card = Array.from(root.querySelectorAll("[data-book-id]"))
            .find((node) => node.dataset.bookId === anchor.book);
        requestAnimationFrame(() => {
            if (card) {
                pane.scrollTop += card.getBoundingClientRect().top - pane.getBoundingClientRect().top - anchor.offset;
                card.focus({preventScroll: true});
            } else {
                pane.scrollTop = anchor.scroll;
            }
        });
    });
}());
