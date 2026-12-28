/* eslint-env es6 */
// Keep original server ordinals for thumbnails, but use a stable ID to reopen a saved page.
window.createDetailFavorites = function(bar, grid, render) {
    "use strict";
    const [all, saved] = bar.querySelectorAll("button");
    const status = bar.querySelector("[role=status]");
    const zh = bar.dataset.zh === "1";
    const standalone = !grid.closest("#bookDetailsModal");
    const state = {filtered: standalone && location.hash === "#favorite-pages", pages: [], decorate, load};
    let revision;
    let snapshot;
    let busy = false;
    let refreshPending = false;
    let byPage = new Map();
    let timer;
    bar.hidden = false;

    function decorate(root = grid) {
        if (!revision) return;
        root.querySelectorAll("a[data-page]").forEach((link) => {
            const page = Number(link.dataset.page);
            const item = byPage.get(page);
            const col = link.parentElement;
            col.classList.toggle("wide-page", !!(state.filtered && item && item.wide));
            link.href = grid.dataset.readUrlBase + (item ? "?favorite=" + item.id : "?p=" + page);
            let star = col.querySelector(".page-star");
            if (!star) {
                // Sibling buttons stay outside both reader links and hover-preview handlers.
                star = document.createElement("button");
                star.type = "button";
                star.className = "page-star";
                col.append(star);
            }
            const label = zh ? "第 " + page + " 頁" : "Page " + page;
            star.title = label + (item ? (zh ? " · 取消收藏" : " · Remove") : (zh ? " · 收藏" : " · Save"));
            star.setAttribute("aria-label", star.title);
            star.setAttribute("aria-pressed", String(!!item));
            star.textContent = item ? "★" : "☆";
            star.onclick = () => load({name: item ? item.name : null, page}, !item);
        });
    }

    function sync() {
        all.setAttribute("aria-pressed", String(!state.filtered));
        saved.setAttribute("aria-pressed", String(state.filtered));
        status.textContent = revision && state.filtered && !state.pages.length ?
            (zh ? "本書尚未收藏任何頁面" : "No saved pages in this book") : "";
    }

    function select(filtered) {
        if (filtered === state.filtered) return;
        state.filtered = filtered;
        if (standalone) {
            const url = new URL(location.href);
            url.hash = filtered ? "favorite-pages" : "";
            history.replaceState(history.state, "", url);
        }
        sync();
        render(true);
    }

    async function load(page, active, undo = false) {
        if (!bar.isConnected) return;
        if (busy) {
            if (!page) refreshPending = true;
            return;
        }
        busy = true;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const options = {cache: "no-store", signal: controller.signal};
            if (page) {
                options.method = "POST";
                options.headers = {"Content-Type": "application/json", "X-CSRFToken": bar.dataset.csrf};
                options.body = JSON.stringify(typeof undo === "string" ?
                    {revision, undo} : {revision, pages: [page], active});
            }
            const response = await fetch(bar.dataset.url, options);
            if (!response.ok || response.redirected) throw new Error("Unavailable");
            const data = await response.json();
            if (!bar.isConnected || (!page && refreshPending)) return;
            // The archive revision alone doesn't track edits from another device.
            const pages = data.items.sort((a, b) => a.page - b.page);
            const next = JSON.stringify([data.revision, pages, data.unresolved]);
            if (!page && next === snapshot) {
                if (!status.querySelector("button")) sync();
                grid.dispatchEvent(new Event("gallery-saved-pages"));
                return;
            }
            clearTimeout(timer);
            revision = data.revision;
            state.pages = pages;
            byPage = new Map(state.pages.map((item) => [item.page, item]));
            saved.textContent = zh ? "已收藏 " + state.pages.length + (bar.querySelector(".gh-locate") ? "" : " 頁") :
                "Saved (" + state.pages.length + ")";
            saved.disabled = false;
            sync();
            if (state.filtered) render(false);
            else decorate();
            snapshot = next;
            grid.dispatchEvent(new Event("gallery-saved-pages"));
            if (page) window.PersonalShelves?.refresh();
            if (page && !undo) {
                status.textContent = active ? (zh ? "已收藏" : "Saved") : (zh ? "已取消收藏" : "Removed");
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = zh ? "復原" : "Undo";
                button.onclick = () => load(page, !active, data.undo || true);
                status.append(button);
                timer = setTimeout(sync, 5000);
            }
        } catch {
            clearTimeout(timer);
            status.textContent = zh ? "收藏無法更新，請重新整理。" : "Saved pages unavailable. Please reload.";
        } finally {
            clearTimeout(timeout);
            busy = false;
            if (refreshPending) {
                refreshPending = false;
                load();
            }
        }
    }

    all.onclick = () => select(false);
    saved.onclick = () => select(true);
    if (standalone) {
        window.addEventListener("calibre-comic-return", () => load());
        window.addEventListener("pageshow", (event) => {
            if (event.persisted) load();
        });
    }
    sync();
    return state;
};
