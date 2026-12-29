/* global showLibraryView, preferredLibraryView, loadLibraryCovers, nativeLibraryCovers, libraryReturn, coverSource, fitCover */
(function () {
    "use strict";
    const toolbar = document.querySelector(".library-toolbar");
    if (!toolbar) return;

    const sort = toolbar.querySelector(".library-sort");
    if (sort) {
        const summary = sort.querySelector("summary");
        const options = sort.querySelector(".library-options");
        const fitMenu = () => {
            if (!sort.open) return;
            const rect = summary.getBoundingClientRect();
            const left = Math.min(rect.left, window.innerWidth - options.offsetWidth - 12);
            options.style.left = Math.max(12, left) - rect.left + "px";
            options.style.maxHeight = Math.max(96, window.innerHeight - rect.bottom - 22) + "px";
        };
        sort.addEventListener("toggle", fitMenu);
        window.addEventListener("resize", fitMenu);
        document.addEventListener("click", (event) => {
            if (!sort.contains(event.target)) sort.open = false;
        });
        sort.addEventListener("focusout", (event) => {
            if (event.relatedTarget && !sort.contains(event.relatedTarget)) sort.open = false;
        });
        sort.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && sort.open) {
                event.preventDefault();
                sort.open = false;
                summary.focus();
            }
        });
    }

    const root = toolbar.closest(".library-results");
    const filter = root.querySelector("#library-filter");
    const buttons = toolbar.querySelectorAll(".library-view button");
    const density = root.querySelector("#library-density");
    let collection = toolbar.dataset.collection;
    let membership = shelfMembership(window.PersonalShelves?.get());
    let grid = root.querySelector("#row-grid");
    let list = root.querySelector("#row-list");
    if (!grid || !list) return;

    function remember(key, value) {
        try {
            localStorage.setItem(key, value);
        } catch {
            // Private browsing can deny storage. Keep this document usable.
        }
    }
    // Ranked searches with URL filters wait for filterPage() in this task.
    if (!toolbar.querySelector(".library-view [aria-pressed]")) showLibraryView();
    let view = list.hidden ? "grid" : "list";
    let stream;
    buttons.forEach((button) => button.addEventListener("click", () => {
        stream?.dispose(true);
        view = button.id === "list-button" ? "list" : "grid";
        remember("library.view." + collection, view);
        showLibraryView(view);
        if (filter.hasAttribute("data-local")) filterPage();
        startStream();
        loadLibraryCovers(grid);
    }));
    density.addEventListener("change", () => {
        remember("library.density." + view, density.value);
        (view === "list" ? list : grid).dataset.density = density.value;
        queueCovers();
    });
    // Updating the ancestor during resize delivery can invalidate an earlier
    // grid measurement in WebKit. Coalesce writes at the next frame boundary.
    let toolbarFrame = null;
    new ResizeObserver(() => {
        if (toolbarFrame !== null) return;
        toolbarFrame = requestAnimationFrame(() => {
            toolbarFrame = null;
            const height = getComputedStyle(toolbar).position === "sticky" ? toolbar.offsetHeight : 0;
            const value = height + "px";
            if (root.style.getPropertyValue("--library-tools-height") !== value) {
                root.style.setProperty("--library-tools-height", value);
            }
        });
    }).observe(toolbar);

    // Relevance-ranked searches only have the current page available locally.
    const fields = filter.elements;
    const criteria = Array.from(filter.querySelectorAll("input[type=search], select"));
    const feedback = root.querySelector("#library-feedback");
    // The bulk action uses the server's complete search, not filtered rows.
    function updateShelf(busy = false) {
        const shelf = document.getElementById("shelf-actions");
        if (shelf) shelf.hidden = busy || criteria.some((field) => field.value);
    }
    function filterPage() {
        const fold = (text) => text.normalize("NFKC").toLowerCase();
        const terms = fold(fields.quick.value).trim().split(/\s+/);
        const rows = list.querySelectorAll("tbody tr[data-book-id]");
        let count = 0;
        grid.querySelectorAll(".book[data-book-id]").forEach((book, i) => {
            const values = Array.from(book.querySelectorAll(".library-title-link, .library-credits dd"),
                (item) => item.textContent);
            const text = fold(values.join(" ") + " " + (book.dataset.tags || ""));
            const match = terms.every((term) => text.includes(term)) &&
                (!fields.stars.value || fields.stars.value === book.dataset.rating) &&
                (!fields.read_state.value || fields.read_state.value === book.dataset.readState);
            book.hidden = !match;
            if (rows[i]) rows[i].hidden = !match;
            if (match) count++;
        });
        feedback.firstElementChild.hidden = count > 0;
        updateShelf();
    }
    if (filter.hasAttribute("data-local")) filterPage();

    // Refresh just the result rows and navigation so typing never loses focus.
    const end = document.getElementById("library-end");
    const pane = root.closest(".col-sm-10");
    const account = document.getElementById("cover-editor")?.dataset.account;
    const preview = root.querySelector("#library-preview");
    let directory = pane.querySelector(".filterheader[data-library-directory]");
    const sidebar = document.querySelector("#scnd-nav.library-sidebar");
    const backLink = document.querySelector("#library-nav .plexBack a");
    const originalBack = backLink?.getAttribute("href");
    const entryPoint = history.state?.libraryPage?.entry || 0;
    const positions = new Map();
    let currentEntry = entryPoint;
    let lastEntry = currentEntry;
    let pending;
    let timer;
    // One inert, never-mounted pair per document. A fresh authorized response
    // is required even on a hit. Never snapshot streamed rows or live actions.
    let latest;
    window.addEventListener("pagehide", () => {
        latest = null;
    });
    if (directory) root.remove();

    function syncNavigation(next, section) {
        // A partial navigation leaves the tablet's modal sidebar mounted.
        document.querySelector("#gallery-navigation[open]")?.close();
        if (sidebar?.closest(".navbar-collapse.in")) document.querySelector("#library-nav .navbar-toggle")?.click();
        const title = next.querySelector("title");
        if (title) document.title = title.textContent;
        document.body.classList.replace(collection, section);
        toolbar.dataset.collection = collection = section;
        const fresh = next.getElementById("scnd-nav");
        if (sidebar && fresh) {
            const selected = fresh.querySelector(".ls-custom")?.dataset.selected || "";
            const custom = sidebar.querySelector(".ls-custom");
            if (custom) custom.dataset.selected = selected;
            const active = selected ? "nav_" + selected : fresh.querySelector("li > a[aria-current]")?.parentElement.id;
            sidebar.querySelectorAll("a[aria-current]").forEach((link) => link.removeAttribute("aria-current"));
            if (active) document.getElementById(active)?.querySelector("a")?.setAttribute("aria-current", "page");
        }
        if (backLink) {
            const href = currentEntry === entryPoint ? originalBack : history.state.libraryPage.previous;
            backLink.parentElement.classList.toggle("noBack", !href);
            if (href) {
                backLink.href = href;
                backLink.removeAttribute("aria-disabled");
            } else {
                backLink.removeAttribute("href");
                backLink.setAttribute("aria-disabled", "true");
            }
        }
    }

    function recordPage(url, section, order, saved) {
        if (saved) {
            currentEntry = saved.entry;
            positions.delete(currentEntry);
            return;
        }
        const current = {...history.state?.libraryPage, collection, entry: currentEntry,
            order: directory ? null : grid.dataset.pageOrder};
        history.replaceState({...history.state, libraryPage: current}, "");
        const page = {collection: section, order, entry: ++lastEntry, previous: location.href};
        history.pushState({libraryPage: page}, "", url);
        currentEntry = lastEntry;
    }

    // Read only the current grid after navigation, filtering or stream restoration.
    // A fling needs its landing row first. Speculate again once the jump settles.
    let coverFrame;
    let waitingCover;
    let settle;
    let flinging = false;
    let previousTop = pane.scrollTop;
    let direction = 1;
    function queueCovers() {
        if (coverFrame) return;
        coverFrame = requestAnimationFrame(() => {
            coverFrame = null;
            if (document.hidden || grid.hidden || !grid.isConnected) return;
            // Don't warm the outgoing grid while the destination is in flight.
            waitingCover = loadLibraryCovers(grid, settle || pending ? 0 : direction, flinging);
        });
    }
    function checkWaitingCover(event) {
        if (event.target === waitingCover) queueCovers();
    }
    root.addEventListener("load", checkWaitingCover, true);
    root.addEventListener("error", checkWaitingCover, true);
    const coverSize = new ResizeObserver(queueCovers);
    coverSize.observe(root);
    coverSize.observe(pane);
    // A stream rebase can happen mid-fling. Only the quiet timer ends it.
    function deferAhead(fast = flinging) {
        flinging = fast;
        clearTimeout(settle);
        settle = setTimeout(() => {
            settle = null;
            flinging = false;
            queueCovers();
        }, 150);
    }
    pane.addEventListener("scroll", () => {
        const delta = pane.scrollTop - previousTop;
        previousTop = pane.scrollTop;
        if (delta) direction = Math.sign(delta);
        // Row-sized steps still overlap the viewport. Only skip rows on long jumps.
        const distance = Math.abs(delta) / pane.clientHeight;
        if (delta && (flinging || distance > 0.125)) deferAhead(flinging || distance > 0.5);
        queueCovers();
    }, {passive: true});
    window.addEventListener("pageshow", queueCovers);
    window.addEventListener("calibre-comic-return", queueCovers);
    window.addEventListener("resize", queueCovers);
    document.addEventListener("visibilitychange", queueCovers);

    function cardById(id) {
        return id && grid.querySelector("[data-book-id=\"" + CSS.escape(id) + "\"]");
    }

    function navigate(url, saved = null, paging = true) {
        // The same URL can occur twice in history with different scroll offsets.
        // A superseding jump still leaves the same entry, but refresh already disposed its stream.
        if (!pending || !positions.has(currentEntry)) {
            const book = stream?.anchor();
            const card = cardById(book?.id);
            positions.set(currentEntry, {
                top: pane.scrollTop,
                book,
                next: card?.nextElementSibling?.dataset.bookId,
                previous: card?.previousElementSibling?.dataset.bookId,
                initial: directory?.querySelector(".char.active")?.textContent,
                sortedName: directory?.querySelector("#sort_name")?.classList.contains("active"),
                ascending: directory?.querySelector("#asc")?.classList.contains("active")
            });
        }
        if (positions.size > 32) positions.delete(positions.keys().next().value);
        clearTimeout(timer);
        if (pending) pending.abort();
        refresh(false, url, saved, paging);
    }

    function canPage(url) {
        return (directory || grid.dataset.pageOrder) && url.origin === location.origin && !url.hash &&
            !new URL(location.href).searchParams.has("no_partial");
    }

    // Speculate only on versioned covers. The click always requests fresh
    // results, permissions and controls; no prefetched HTML enters history.
    let warm;
    let hover;
    let nextWarm = 0;
    function stopWarming() {
        clearTimeout(hover);
        if (!warm) return;
        clearTimeout(warm.expiry);
        warm.controller.abort();
        for (const image of warm.images) {
            if (!image.complete) image.removeAttribute("src");
        }
        warm = null;
    }

    function pagerKey(path) {
        // Flask omits the default book ID and page number on the first page.
        const parts = path.replace(/\/$/, "").split("/" + collection + "/");
        if (parts.length !== 2) return null;
        const [sortKey, id = "1", page = "1", extra] = parts[1].split("/");
        if (![grid.dataset.pageOrder, "stored"].includes(sortKey) || typeof extra !== "undefined" ||
            !/^\d+$/.test(id) || !/^\d+$/.test(page)) return null;
        return parts[0] + "/" + id;
    }

    async function warmPage(link) {
        if (stream?.loading(link.href) || document.querySelector("#comic-immersive[open]")) return;
        const connection = navigator.connection;
        const order = grid.dataset.pageOrder;
        if (!link.isConnected || pending || directory || !account || !order || view !== "grid" ||
            document.hidden || document.readyState !== "complete" || !navigator.onLine ||
            connection?.saveData || /^(slow-2g|2g|3g)$/.test(connection?.effectiveType) ||
            performance.now() < nextWarm || warm?.href === link.href) return;
        const url = new URL(link.href);
        const key = pagerKey(url.pathname);
        if (!canPage(url) || !key || key !== pagerKey(location.pathname) || url.href === location.href) return;
        stopWarming();
        nextWarm = performance.now() + 750;
        const controller = new AbortController();
        const images = [];
        warm = {href: url.href, controller, images, expiry: setTimeout(stopWarming, 6000)};
        try {
            const response = await fetch(url, {
                signal: controller.signal, priority: "low", redirect: "error", cache: "no-store",
                headers: {"X-Library-Prefetch": "covers", "X-Library-Restore-Order": order}
            });
            if (!response.ok || !response.headers.get("Content-Type")?.startsWith("application/json")) return;
            const data = await response.json();
            if (controller.signal.aborted || String(data.account) !== account || data.order !== order ||
                data.collection !== collection || !Array.isArray(data.covers)) return;
            const columns = getComputedStyle(grid).gridTemplateColumns.split(" ").length;
            const height = grid.querySelector(".book:not([hidden]) .library-cover img")?.getBoundingClientRect().height;
            if (!height) return;
            for (const src of data.covers.slice(0, Math.min(6, columns))) {
                if (controller.signal.aborted || document.querySelector("#comic-immersive[open]")) return;
                const address = new URL(src, location.href);
                if (address.origin !== location.origin || !/\/cover\/\d+\/sm$/.test(address.pathname) ||
                    !address.searchParams.get("c")) continue;
                const image = new Image();
                images.push(image);
                image.setAttribute("fetchpriority", "low");
                image.src = coverSource(address.href, height);
                await image.decode();
            }
        } catch {
            // Canceled or unavailable hints never block ordinary navigation.
        }
    }
    const pagerSelector = ".library-pager a[href]:not([target]):not([download])";
    pane.addEventListener("pointerover", (event) => {
        if (event.pointerType !== "mouse" || event.buttons) return;
        const link = event.target.closest(pagerSelector);
        if (!link || link.contains(event.relatedTarget)) return;
        clearTimeout(hover);
        hover = setTimeout(() => warmPage(link), 180);
    });
    pane.addEventListener("pointerout", (event) => {
        const link = event.target.closest(pagerSelector);
        if (event.pointerType !== "mouse" || !link || link.contains(event.relatedTarget)) return;
        clearTimeout(hover);
        if (!pending && warm?.href === link.href) stopWarming();
    });
    pane.addEventListener("pointerdown", (event) => {
        const link = event.target.closest(pagerSelector);
        if (link && event.isPrimary && event.pointerType === "touch") warmPage(link);
    });
    pane.addEventListener("pointercancel", stopWarming);
    buttons.forEach((button) => button.addEventListener("click", stopWarming));
    document.addEventListener("visibilitychange", stopWarming);
    window.addEventListener("pagehide", stopWarming);

    // Only intercept links generated for compatible book lists. Manual shelf
    // sorting can persist a new shelf order and must use native navigation.
    document.addEventListener("click", (event) => {
        const link = event.target.closest("a[href]");
        if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
            event.shiftKey || event.altKey || link.target || link.hasAttribute("download")) return;
        if (link === backLink && currentEntry !== entryPoint) {
            event.preventDefault();
            history.back();
            return;
        }
        const paging = !!link.closest(".library-pager");
        if (!paging && !link.matches(".library-options a, #books-table thead a, a[data-library-link], " +
            "[data-library-directory] .row a, #nav_new > a, #nav_recent > a, #nav_read > a, #nav_unread > a, " +
            "#nav_later > a, #nav_reading > a, #nav_favorite > a, #nav_author > a, #nav_category > a, " +
            "#nav_publisher > a, .ls-custom .ls-smart > a")) return;
        const url = new URL(link.href);
        if (!canPage(url)) return;
        event.preventDefault();
        if (sort) sort.open = false;
        navigate(url, null, paging);
    });
    window.addEventListener("popstate", (event) => {
        const saved = event.state?.libraryPage;
        if (!saved) return;
        if (saved.entry === currentEntry && !pending) return;
        navigate(new URL(location.href), saved, false);
    });
    window.addEventListener("pagehide", () => {
        clearTimeout(timer);
        if (pending) pending.abort();
    });

    async function refresh(keepPage = false, destination = null, saved = null, paging = false) {
        stream?.dispose();
        stream = null;
        clearTimeout(hover);
        if (!paging || warm?.href !== destination?.href) stopWarming();
        const back = !!saved;
        const url = destination || new URL(keepPage ? window.location.href : filter.action);
        if (!destination) {
            for (const [key, value] of new FormData(filter)) {
                if (value) url.searchParams.set(key, value);
                else if (keepPage) url.searchParams.delete(key);
            }
        }
        const request = new AbortController();
        pending = request;
        root.setAttribute("aria-busy", "true");
        try {
            const order = paging ? grid.dataset.pageOrder : saved?.order;
            const headers = order ? {"X-Library-Restore-Order": order} : {};
            const revisit = account && destination && !paging && !back && !url.search &&
                (url.href === sidebar?.querySelector("#nav_new > a")?.href ||
                 url.href === sidebar?.querySelector("#nav_recent > a")?.href);
            if (latest && performance.now() - latest.time > 30000) latest = null;
            if (revisit) headers["X-Library-Rows"] = latest?.revision || "initial";
            const response = await fetch(url, {signal: request.signal, headers, cache: "no-store"});
            if (!response.ok || (destination && response.redirected)) throw new Error("Library query failed");
            const result = document.createElement("template");
            result.innerHTML = await response.text();
            if (pending !== request || request.signal.aborted) return;
            const next = result.content;
            const revision = revisit && response.headers.get("X-Library-Rows");
            const reuse = next.getElementById("reuse-library-rows");
            if (reuse) {
                if (!revision || revision !== latest?.revision ||
                    account !== next.getElementById("cover-editor")?.dataset.account) {
                    latest = null;
                    throw new Error("Unverified library rows");
                }
                reuse.replaceWith(latest.grid.cloneNode(true), latest.list.cloneNode(true));
            }
            const nextGrid = next.querySelector("#row-grid");
            const nextList = next.querySelector("#row-list");
            const nextFilter = next.querySelector("#library-filter");
            const nextToolbar = next.querySelector(".library-toolbar");
            const nextEnd = next.getElementById("library-end");
            const nextDirectory = next.querySelector(".filterheader[data-library-directory]");
            const section = nextToolbar?.dataset.collection;
            if (!nextGrid || !nextList || !nextEnd || !nextFilter || nextFilter.hasAttribute("data-local") ||
                !section || !nextToolbar.querySelector(".library-title") ||
                ((!destination || paging) && section !== collection) ||
                (back && section !== saved.collection) ||
                account !== next.getElementById("cover-editor")?.dataset.account ||
                (destination && !nextDirectory && (!nextGrid.dataset.pageOrder ||
                    (order && nextGrid.dataset.pageOrder !== order)))) {
                if (back) location.reload();
                else window.location.assign(url.href);
                return;
            }
            const position = back ? positions.get(saved.entry) : null;
            if (revision && !reuse && section === "newest" && nextGrid.dataset.pageOrder === "new") {
                latest = {revision, time: performance.now(), grid: nextGrid.cloneNode(true), list: nextList.cloneNode(true)};
            }
            const top = position?.top || 0;
            const nextView = section === collection ? view : preferredLibraryView(section);
            stopWarming();
            feedback.lastElementChild.hidden = true;
            if (account) window.PersonalShelves?.refreshTokens?.(next);
            if (destination) {
                if (preview.open) preview.close();
                hideCover();
                recordPage(url, section, nextGrid.dataset.pageOrder, saved);
                syncNavigation(next, section);
                pane.querySelectorAll("[data-library-directory]").forEach((part) => part.remove());
                directory = nextDirectory;
                if (directory) {
                    root.remove();
                    end.replaceChildren();
                    end.before(...next.querySelectorAll("[data-library-directory]"));
                    document.dispatchEvent(new CustomEvent("library-directory", {detail: position}));
                    pane.scrollTop = top;
                    return;
                }
                if (!root.isConnected) end.before(root);
                root.hidden = false;
                view = nextView;
                filter.action = nextFilter.getAttribute("action");
                for (const field of criteria) field.value = nextFilter.elements[field.name].value;
                // Keep the sort menu's listeners but refresh all labels, selected
                // items, random action and smart-shelf criteria as one unit.
                const nextSort = nextToolbar.querySelector(".library-sort");
                for (const selector of ["summary", ".library-options"]) {
                    sort.querySelector(selector).replaceChildren(...nextSort.querySelector(selector).childNodes);
                }
                nextSort.replaceWith(sort);
                toolbar.querySelector(".library-order").replaceWith(nextToolbar.querySelector(".library-order"));
                membership = shelfMembership(window.PersonalShelves?.get());
            } else {
                history.replaceState(history.state, "", response.redirected ? response.url : url);
            }
            grid.replaceWith(nextGrid);
            list.replaceWith(nextList);
            grid = nextGrid;
            list = nextList;
            window.PersonalShelves?.mount(root);
            showLibraryView(view);
            feedback.firstElementChild.hidden = !!nextGrid.querySelector(".book");
            toolbar.querySelector(".library-title").replaceWith(nextToolbar.querySelector(".library-title"));
            toolbar.querySelectorAll(".library-order a").forEach((link) => {
                const replacement = next.getElementById(link.id);
                if (replacement) link.href = replacement.getAttribute("href");
            });
            toolbar.querySelector(".library-pager")?.remove();
            const pager = next.querySelector(".library-toolbar .library-pager");
            if (pager) toolbar.append(pager);
            end.replaceChildren(...nextEnd.childNodes);
            initPager();
            const shelf = next.querySelector("#shelf-actions");
            if (shelf) {
                document.getElementById("shelf-actions")?.remove();
                grid.before(shelf);
            }
            updateShelf();
            if (!keepPage) pane.scrollTop = top;
            startStream(position?.book);
            if (stream && position?.book) {
                const id = [position.book.id, position.next, position.previous].find(cardById);
                if (id) stream.restore({...position.book, id});
            }
            loadLibraryCovers(grid);
            if (destination && !back) {
                const heading = toolbar.querySelector("h2");
                heading.tabIndex = -1;
                heading.focus({preventScroll: true});
            }
        } catch (error) {
            if (request.signal.aborted) return;
            if (!destination) feedback.lastElementChild.hidden = false;
            else if (back || location.href === url.href) location.reload();
            else location.assign(url.href);
        } finally {
            if (pending === request) {
                pending = null;
                root.removeAttribute("aria-busy");
            }
        }
    }
    function shelfMembership(state) {
        return collection.startsWith("personal-") ? state?.[collection.slice("personal-".length)]?.join(",") ?? null : null;
    }
    document.addEventListener("personal-shelves", ({detail}) => {
        const next = shelfMembership(detail);
        if (membership !== null && membership !== next) {
            clearTimeout(timer);
            if (pending) pending.abort();
            refresh(true);
        }
        membership = next;
    });
    function schedule(delay) {
        stream?.dispose(true);
        stream = null;
        stopWarming();
        clearTimeout(timer);
        if (pending) pending.abort();
        feedback.lastElementChild.hidden = true;
        updateShelf(true);
        if (filter.hasAttribute("data-local")) {
            filterPage();
            startStream();
        } else {
            timer = setTimeout(refresh, delay);
        }
    }
    // The search drawer submits repeated tag keys and a complete server-side
    // filter set in one navigation. Never partially apply its draft.
    if (!filter.hasAttribute("data-search-panel")) {
        fields.quick.addEventListener("input", (e) => {
            if (!e.isComposing) schedule(260);
        });
        fields.quick.addEventListener("compositionend", () => schedule(260));
        filter.querySelectorAll("select").forEach((item) => item.addEventListener("change", () => schedule(0)));
        filter.addEventListener("submit", (e) => {
            e.preventDefault();
            schedule(0);
        });
        filter.addEventListener("reset", (e) => {
            e.preventDefault();
            for (const field of criteria) field.value = "";
            schedule(0);
        });
    }
    initPager();
    startStream(libraryReturn && history.state?.bookAnchor);
    document.removeEventListener("DOMContentLoaded", nativeLibraryCovers);
    pane.removeEventListener("scroll", nativeLibraryCovers);
    if (nativeLibraryCovers.settle) {
        clearTimeout(nativeLibraryCovers.settle);
        deferAhead(true);
    }
    if (libraryReturn) {
        const saved = history.state?.libraryScroll;
        if (saved?.account === account) pane.scrollTop = saved.top;
        stream?.restore(history.state?.bookAnchor);
        resetCoverWindow();
        loadLibraryCovers(grid);
    }
    window.addEventListener("library-continuous", () => {
        stream?.dispose(true);
        startStream();
    });

    // Restoring the anchor after a prepend or eviction can move scrollTop
    // opposite to the reading direction. Rebase before the next scroll event.
    function resetCoverWindow(before = false) {
        previousTop = pane.scrollTop;
        direction = before ? -1 : 1;
        deferAhead();
        queueCovers();
    }

    function startStream(saved) {
        resetCoverWindow();
        stream = null;
        const pager = toolbar.querySelector(".library-pager");
        const order = grid.dataset.streamOrder;
        const current = new URL(location.href);
        if (grid.dataset.rank && current.searchParams.get("rank") !== grid.dataset.rank) {
            current.searchParams.set("rank", grid.dataset.rank);
            history.replaceState(history.state, "", current);
        }
        if (!pager || !account || !order || directory || view !== "grid" || current.searchParams.has("no_partial") ||
            (filter.hasAttribute("data-local") && criteria.some((field) => field.value))) return;
        function describe(nav, rows, url) {
            const link = (rel) => {
                const path = nav.querySelector("a[rel=" + rel + "]")?.getAttribute("href");
                return path ? new URL(path, url).href : null;
            };
            return {url, number: Number(nav.dataset.page), size: Number(nav.dataset.size),
                total: Number(nav.dataset.total), prev: link("prev"), next: link("next"),
                pager: nav.cloneNode(true), rows};
        }
        async function load(url, signal) {
            if (pending) return;
            stopWarming();
            const response = await fetch(url, {signal, priority: "low", redirect: "error", cache: "no-store",
                headers: {"X-Library-Prefetch": "page", "X-Library-Restore-Order": order}});
            if (!response.ok) return;
            const template = document.createElement("template");
            template.innerHTML = await response.text();
            const doc = template.content;
            const nextGrid = doc.querySelector("#row-grid");
            const nav = doc.querySelector(".library-toolbar .library-pager");
            const rows = doc.querySelector("#row-list");
            if (signal.aborted || !nav || !rows || nextGrid?.dataset.streamOrder !== order ||
                nextGrid.dataset.rank !== grid.dataset.rank || nextGrid.dataset.snapshot !== grid.dataset.snapshot ||
                doc.querySelector(".library-toolbar")?.dataset.collection !== collection ||
                doc.getElementById("cover-editor")?.dataset.account !== account) return;
            const page = describe(nav, rows, url);
            page.actions = doc.getElementById("shelf-actions");
            page.actions?.remove();
            rows.remove();
            window.PersonalShelves?.mount(nextGrid);
            page.cards = Array.from(nextGrid.children);
            return page;
        }
        function activate(page) {
            const nav = page.pager;
            for (const target of [pager, end.querySelector(".library-bottom")]) {
                target.replaceChildren(...nav.cloneNode(true).childNodes);
                target.dataset.page = page.number;
            }
            end.querySelector("#library-page-number").defaultValue = page.number;
            if (grid.dataset.rank) {
                document.getElementById("shelf-actions")?.remove();
                if (page.actions) grid.before(page.actions);
            }
            list.replaceWith(page.rows);
            list = page.rows;
        }
        const initial = describe(pager, list, location.href);
        initial.origin = saved?.account === account && saved.page === initial.number && Number.isInteger(saved.origin)
            ? saved.origin : initial.number;
        initial.actions = document.getElementById("shelf-actions");
        stream = window.bookStream?.({pane, grid, account, initial, load, activate, status: pager,
            onExtend: resetCoverWindow});
    }

    // A list stays text-only until the reader asks to preview a particular cover.
    const statusForm = preview.querySelector("form");
    const uncertain = new Set();
    let updating = false;
    let floating;
    let hoverTimer;
    let holdTimer;
    let heldLink;
    let startX, startY;
    function previewImage(book) {
        const image = book.querySelector(".library-cover img").cloneNode();
        image.loading = "eager";
        fitCover(image, image.dataset.src || image.getAttribute("src"), 265);
        return image;
    }
    function cardFor(link) {
        return cardById(link.closest("[data-book-id]").dataset.bookId);
    }
    function openPreview(link) {
        const book = cardFor(link);
        const title = book.querySelector(".library-title-link");
        preview.querySelector("#library-preview-name").textContent = title.textContent;
        preview.querySelector(".library-preview-go").href = title.href;
        const position = preview.querySelector(".library-preview-position");
        position.textContent = book.dataset.position || position.dataset[book.dataset.readState];
        if (statusForm) {
            statusForm.action = book.dataset.toggleUrl;
            const action = statusForm.querySelector("button");
            const finished = book.dataset.readState === "read";
            statusForm.elements.read_status.disabled = finished;
            action.textContent = finished ? action.dataset.undo : action.dataset.finish;
            action.disabled = updating || uncertain.has(statusForm.action);
            preview.querySelector("[role=alert]").hidden = !uncertain.has(statusForm.action);
        }
        preview.querySelector(".library-preview-cover").replaceChildren(previewImage(book));
        preview.querySelector(".library-preview-fields").replaceChildren(
            book.querySelector(".library-credits").cloneNode(true)
        );
        if (window.PersonalShelves) {
            const id = Number(book.dataset.bookId);
            preview.querySelector(".library-preview-fields").append(
                window.PersonalShelves.button(id, "favorite", true),
                window.PersonalShelves.button(id, "later", true),
                window.PersonalShelves.customSelect(id)
            );
        }
        preview.showModal();
    }
    function hideCover() {
        clearTimeout(hoverTimer);
        if (floating) floating.remove();
    }
    root.addEventListener("pointerover", (event) => {
        const link = event.target.closest("#row-list .library-title-link");
        if (!link || event.pointerType !== "mouse") return;
        hideCover();
        hoverTimer = setTimeout(() => {
            if (!link.isConnected || list.hidden) return;
            const rect = link.getBoundingClientRect();
            floating = previewImage(cardFor(link));
            floating.className = "library-cover-float";
            floating.style.left = Math.min(rect.right + 8, window.innerWidth - 190) + "px";
            floating.style.top = Math.max(6, Math.min(rect.top - 64, window.innerHeight - 275)) + "px";
            document.body.append(floating);
        }, 450);
    });
    root.addEventListener("pointerout", hideCover);
    document.addEventListener("scroll", hideCover, true);
    document.addEventListener("keydown", hideCover);
    root.addEventListener("pointerdown", (event) => {
        clearTimeout(holdTimer);
        heldLink = null;
        const link = event.target.closest(".library-cover,.library-title-link");
        if (!link || event.pointerType !== "touch" || !event.isPrimary) return;
        startX = event.clientX;
        startY = event.clientY;
        holdTimer = setTimeout(() => {
            if (!link.isConnected) return;
            heldLink = link;
            openPreview(link);
        }, 500);
    });
    root.addEventListener("pointermove", (event) => {
        if (event.pointerType === "touch" && Math.hypot(event.clientX - startX, event.clientY - startY) > 10) {
            clearTimeout(holdTimer);
        }
    });
    ["pointerup", "pointercancel"].forEach((type) => {
        document.addEventListener(type, () => clearTimeout(holdTimer));
    });
    root.addEventListener("click", (event) => {
        if (heldLink && heldLink.contains(event.target)) event.preventDefault();
        const button = event.target.closest(".library-peek");
        if (button) openPreview(button);
        heldLink = null;
    });
    preview.querySelector(":scope > button").addEventListener("click", () => preview.close());
    statusForm?.addEventListener("submit", async (event) => {
        event.preventDefault();
        const action = statusForm.querySelector("button");
        if (action.disabled) return;
        updating = action.disabled = true;
        const data = new FormData(statusForm);
        const url = statusForm.action;
        try {
            const response = await fetch(url, {method: "POST", body: data});
            if (!response.ok || response.redirected) throw new Error("Read status not saved");
            // Re-evaluate membership, sort order and bookmarks together.
            window.location.reload();
        } catch {
            // A lost response does not mean the toggle failed. Never retry blindly.
            uncertain.add(url);
            updating = false;
            action.disabled = uncertain.has(statusForm.action);
            preview.querySelector("[role=alert]").hidden = !action.disabled;
        }
    });

    function initPager() {
        const dialog = document.getElementById("library-jump-dialog");
        if (!dialog) return;
        const form = dialog.querySelector("form");
        const input = form.querySelector("input");
        for (const pager of pane.querySelectorAll(".library-pager")) {
            pager.onclick = (event) => {
                if (!event.target.closest(".library-jump")) return;
                form.reset();
                dialog.showModal();
                input.select();
            };
        }
        form.querySelector("button[type=button]").addEventListener("click", () => dialog.close());
        form.addEventListener("submit", (event) => {
            event.preventDefault();
            // The last-page link always has a numeric path segment, including on
            // the root page. Keep the server-generated prefix and query intact.
            const url = new URL(form.dataset.lastUrl, window.location.href);
            url.pathname = url.pathname.replace(/\d+\/?$/, String(input.valueAsNumber));
            dialog.close();
            if (input.valueAsNumber === Number(input.defaultValue)) return;
            if (canPage(url)) navigate(url);
            else window.location.assign(url.href);
        });
    }
}());
