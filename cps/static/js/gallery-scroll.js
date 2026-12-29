/* eslint-env es2021 */
// Size the initial cards before any image can paint. Slots keep this same
// geometry when a thumbnail is unmounted, fails, or arrives out of order.
window.prepareGalleryGrid = function(grid, bar) {
    "use strict";
    if (!window.IntersectionObserver || !window.ResizeObserver || !window.HTMLDialogElement) return;
    const pages = grid.galleryPages;
    const saved = pages.favorites;
    const group = bar.querySelector(".gh-density");
    const select = group.querySelector("select");
    const key = "gallery-density." + group.dataset.account + "." + window.calibreDeviceType;
    const mask = grid.dataset.pageLayout || "";
    const landscape = mask.split("1").length - 1 > mask.length * 0.6;
    const valid = () => mask.length > 0 && mask.length === pages.count();
    const sizeSlot = (cell, index) => {
        const wide = saved.filtered ? saved.pages[index - 1]?.wide : valid() && mask[index - 1] === "1";
        cell.classList.toggle("gh-wide", !!wide);
    };
    try {
        const value = localStorage.getItem(key);
        if (Array.from(select.options).some((option) => option.value === value)) select.value = value;
    } catch { /* Storage can be unavailable in a private window. */ }
    group.setAttribute("aria-label", select.getAttribute("aria-label"));
    const buttons = Array.from(select.options, (option) => {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = option.textContent;
        button.onclick = () => {
            if (option.selected) return;
            select.value = option.value;
            select.dispatchEvent(new Event("change"));
        };
        group.append(button);
        return button;
    });
    function measure() {
        const w = grid.clientWidth;
        const compact = w < 660;
        const horizontal = valid() && landscape && !saved.filtered;
        const dense = select.value === "dense";
        const large = select.value === "large";
        const unit = dense ? 132 : large ? 222 : w > 1800 ? (horizontal ? 180 : 170) : w < 1100 ? 150 : 160;
        const gap = compact || dense ? 7 : 10;
        const columns = compact ? (dense ? 4 : large ? 2 : 3) : Math.round((w + gap) / unit);
        const row = (((w + gap) / columns) - gap) * (horizontal ? 0.75 : 1.4375);
        grid.classList.toggle("gh-horizontal", horizontal);
        grid.style.setProperty("--gh-columns", columns);
        grid.style.setProperty("--gh-gap", gap + "px");
        grid.style.gridAutoRows = Math.max(1, row) + "px";
        buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(i === select.selectedIndex)));
        return {columns, row, gap, compact};
    }
    grid.closest(".book-meta").classList.add("gh-fluid");
    pages.layout = {measure, sizeSlot, select, key};
    // Keep native lazy loading if the deferred gallery hub fails to initialize.
    document.addEventListener("DOMContentLoaded", () => {
        if (pages.render) return;
        pages.layout = null;
        grid.querySelectorAll("img[data-thumbnail]").forEach((image) => {
            image.src = image.dataset.thumbnail;
            delete image.dataset.thumbnail;
        });
    }, {once: true});
    group.hidden = false;
    select.disabled = true;
    buttons.forEach((button) => {
        button.disabled = true;
    });
};

window.initGalleryScroll = function(grid, meta, bar, t) {
    "use strict";
    if (!window.IntersectionObserver || !window.ResizeObserver) return;
    const pages = grid.galleryPages;
    const layout = pages.layout;
    if (!layout) return;
    const saved = pages.favorites;
    const all = bar.querySelector("button");
    const pane = grid.closest(".comic-pane");
    const root = pane && /auto|scroll/.test(getComputedStyle(pane).overflowY) ? pane : null;
    const viewport = root || window;
    const height = () => root ? root.clientHeight : innerHeight;
    const top = () => root ? root.getBoundingClientRect().top : 0;
    const scroll = () => root ? root.scrollTop : scrollY;
    const end = document.createElement("div");
    end.className = "gh-end";
    end.textContent = t("已到最後一頁", "End of gallery");
    document.getElementById("thumbs-nav").replaceWith(end);
    meta.classList.add("gh-continuous");
    const hub = meta.querySelector("#gallery-hub");
    const discovery = hub.dataset.discovery && hub.querySelector(".gh-discover");

    const book = grid.dataset.bookId;
    const account = document.querySelector("nav.navigation")?.dataset.account;
    const density = bar.querySelector(".gh-density");
    const user = density.dataset.account;
    // Immersive navigation recreates the gallery frame when going back a book.
    const owner = window.frameElement && window.parent.CalibreImmersive?.owns(window) ? window.parent : window;
    const previous = window.frameElement?.savedPosition || owner.history.state?.galleryScroll;
    const positions = previous?.book === book && previous.account === account ? previous : {book, account};
    const mode = () => saved.filtered ? "saved" : "all";
    let tab = mode();
    let observer, step, width, paneHeight, frame;
    let idle;
    const cells = grid.children;

    // Extra requests must not hold up the load event that starts reader prefetch.
    const waiting = new Set();
    const active = new Set();
    const retries = new Map();
    let retryEpoch = 0;
    function stopRetries() {
        retries.clear();
        retryEpoch++;
    }
    window.addEventListener("pagehide", stopRetries);
    document.addEventListener("visibilitychange", stopRetries);
    const limit = 6;
    window.addEventListener("load", drain, {once: true});
    function loaded(event) {
        event.target.onload = event.target.onerror = null;
        active.delete(event.target);
        drain();
    }
    function cancel(image) {
        retries.delete(image);
        waiting.delete(image);
        if (!active.delete(image)) return;
        image.onload = image.onerror = null;
        // An interrupted retry on a retained card still needs a manual action.
        if (!image.dataset.thumbnail) failed(image);
        image.removeAttribute("src");
    }
    function settle(delay = 120) {
        clearTimeout(idle);
        idle = setTimeout(() => {
            idle = 0;
            drain();
        }, delay);
    }
    function drain() {
        if (!waiting.size && !active.size && !retries.size) return;
        const complete = document.readyState === "complete";
        const start = top();
        const bottom = start + height();
        const visible = [];
        const nearby = [];
        function inView(image) {
            const rect = image.getBoundingClientRect();
            return rect.top < bottom && rect.bottom > start;
        }
        for (const image of waiting) {
            if (inView(image)) visible.push(image);
            else if (complete && !idle) nearby.push(image);
        }
        for (const image of retries.keys()) {
            if (inView(image)) visible.push(image);
            else retries.delete(image);
        }
        // A short reversal can leave all six slow requests inside the observer
        // margin. Free their slots before starting the newly visible row.
        for (const image of active) {
            if (inView(image)) {
                if (image.fetchPriority === "low") image.fetchPriority = "auto";
            } else if (active.size + visible.length > limit) {
                cancel(image);
                if (!image.dataset.thumbnail) continue;
                waiting.add(image);
                if (!idle) nearby.push(image);
            }
        }
        // The visible part of the first batch remains the reader's warm-up gate.
        for (const image of visible) {
            if (retries.has(image) || image.closest(".thumb-col").dataset.index) continue;
            if (complete) image.removeAttribute("loading");
            image.src = image.dataset.thumbnail;
            delete image.dataset.thumbnail;
            waiting.delete(image);
        }
        for (const image of visible.concat(nearby)) {
            if (active.size >= limit) break;
            let src = image.dataset.thumbnail;
            if (retries.has(image)) {
                src = retries.get(image)();
                retries.delete(image);
            }
            if (!src) continue;
            waiting.delete(image);
            active.add(image);
            image.onload = image.onerror = loaded;
            image.fetchPriority = nearby.includes(image) ? "low" : "auto";
            if (complete) image.removeAttribute("loading");
            image.src = src;
        }
    }
    function mount(cell) {
        if (!cell.firstChild) {
            const fragment = pages.build(Number(cell.dataset.index), 0, 1);
            saved.decorate(fragment);
            cell.removeAttribute("tabindex");
            cell.append(...fragment.firstChild.childNodes);
        }
        const image = cell.querySelector("img[data-thumbnail]:not([src])");
        if (image) waiting.add(image);
    }

    function extend(until) {
        const last = Math.min(until, pages.length());
        const fragment = document.createDocumentFragment();
        for (let index = cells.length + 1; index <= last; index++) {
            const cell = document.createElement("div");
            cell.className = "thumb-col";
            cell.dataset.index = index;
            cell.tabIndex = 0;
            if (saved.filtered && saved.pages[index - 1].wide) cell.classList.add("wide-page");
            layout.sizeSlot(cell, index);
            fragment.append(cell);
            observer.observe(cell);
        }
        grid.append(fragment);
        end.hidden = cells.length < pages.length() || cells.length <= pages.batch;
        if (discovery) discovery.hidden = discovery.parentNode !== hub && cells.length < pages.length();
    }

    function watch() {
        observer?.disconnect();
        width = grid.clientWidth;
        paneHeight = height();
        if (discovery) {
            // Keep a single shelf and its active tab across rotations and saved-page filters.
            const parent = hub.clientWidth <= 900 ? end.parentNode : hub;
            if (discovery.parentNode !== parent) parent.append(discovery);
            discovery.hidden = parent !== hub && cells.length < pages.length();
        }
        const {columns, row, gap, compact} = layout.measure();
        step = columns * Math.max(3, Math.ceil(paneHeight / Math.max(1, row)));
        // A wide grid can start two more rows during reader warm-up. Only
        // defer speculative work on entry; a scroll supersedes this timer.
        const warming = !observer && !compact && document.querySelector("script[data-gallery]");
        settle(warming ? 420 : 120);
        // One phone viewport costs about as many images as two desktop rows.
        const margin = Math.round(Math.min(paneHeight, (compact ? 5 : 2) * (row + gap)));
        observer = new IntersectionObserver((entries, source) => {
            if (source !== observer) return;
            for (const {target, isIntersecting} of entries) {
                if (!grid.contains(target)) continue;
                if (isIntersecting) {
                    mount(target);
                    // Leave a screen of empty slots for a fling, independent of image requests.
                    if (cells.length < pages.length() &&
                        (target === grid.lastElementChild || target === cells[Math.max(0, cells.length - step)])) {
                        extend(cells.length + step);
                    }
                } else if (target.firstChild && !target.contains(document.activeElement)) {
                    cancel(target.querySelector("img"));
                    if (!target.dataset.index) continue;
                    target.replaceChildren();
                    target.tabIndex = 0;
                }
            }
            drain();
        }, {root, rootMargin: margin + "px 0px"});
        for (const cell of cells) observer.observe(cell);
    }

    // Store a visible page and its offset, independent of reading progress.
    function remember() {
        if (!cells.length || !grid.clientWidth || width !== grid.clientWidth) return;
        const y = top() + bar.offsetHeight;
        if (!scroll() || grid.getBoundingClientRect().top > y) {
            positions[tab] = {scroll: scroll()};
            return;
        }
        // A portrait can span two landscape rows. Tops stay ordered, bottoms
        // do not. Anchor near the middle so deleting a saved page above the
        // viewport does not shift the first tile into the preceding row.
        let lo = 0;
        let hi = cells.length;
        while (lo < hi) {
            const mid = Math.floor((lo + hi) / 2);
            if (cells[mid].getBoundingClientRect().top > y) hi = mid;
            else lo = mid + 1;
        }
        lo = Math.max(0, lo - 1);
        const rowTop = cells[lo].getBoundingClientRect().top;
        let first = lo;
        while (first && cells[first - 1].getBoundingClientRect().top === rowTop) first--;
        lo = Math.floor((first + lo) / 2);
        const cell = cells[lo];
        if (cell) {
            const link = cell.querySelector("a");
            const page = Number(link?.dataset.page || (tab === "all" ? lo + 1 : saved.pages[lo]?.page));
            const id = tab === "saved" && (link ? new URL(link.href).searchParams.get("favorite") : saved.pages[lo]?.id);
            if (page) positions[tab] = {page, id, offset: cell.getBoundingClientRect().top - y};
        }
    }

    function restore() {
        const point = positions[tab];
        if (!cells.length || !grid.clientWidth || !point) return;
        if (!point.page) {
            viewport.scrollTo(0, point.scroll);
            return;
        }
        let index = point.page;
        if (saved.filtered) {
            index = saved.pages.findIndex((item) => item.id === Number(point.id)) + 1;
            if (!index) index = saved.pages.findIndex((item) => item.page >= point.page) + 1;
        }
        const target = Math.min(index || pages.length(), pages.length());
        // Reserve a full screen below the anchor before setting scrollTop.
        // On tall tablets 28 slots can be less than one viewport.
        extend(target + (2 * step));
        const cell = cells[target - 1];
        mount(cell);
        viewport.scrollBy(0, cell.getBoundingClientRect().top - top() - bar.offsetHeight - point.offset);
    }

    function render(initial) {
        const switching = tab !== mode();
        if (!initial) remember();
        tab = mode();
        if (!initial || (cells.length && cells[0].querySelector("a")?.dataset.page !==
            String(saved.filtered ? saved.pages[0]?.page : 1))) {
            waiting.clear();
            stopRetries();
            active.forEach(cancel);
            const cards = pages.build(1, 0);
            saved.decorate(cards);
            grid.replaceChildren(cards);
        }
        all.textContent = t("全部", "All") + (pages.count() ? " " + pages.count() : "");
        end.hidden = true;
        watch();
        if (switching && !positions[tab]) {
            viewport.scrollBy(0, Math.min(0, grid.getBoundingClientRect().top - top() - bar.offsetHeight));
        } else {
            restore();
        }
        // A late page count creates the first slots here, after hub startup.
        if (!initial && !positions[tab]) pages.startVisible?.();
    }

    pages.render = () => render(false);
    bar.querySelectorAll(".gh-density button, .gh-density select").forEach((control) => {
        control.disabled = false;
    });
    layout.select.onchange = () => {
        remember();
        try {
            localStorage.setItem(layout.key, layout.select.value);
        } catch { /* The selection remains usable without storage. */ }
        watch();
        restore();
    };
    grid.addEventListener("gallery-locate", () => {
        const page = Number(grid.dataset.position);
        if (!page || page > pages.count()) return;
        if (saved.filtered) all.click();
        extend(page + (2 * step));
        const cell = cells[page - 1];
        mount(cell);
        cell.firstChild.focus({preventScroll: true});
        // Animating across a long gallery would request intermediate thumbnails.
        const bounds = cell.getBoundingClientRect();
        const distance = bounds.top - top() + ((bounds.height - height()) / 2);
        const smooth = Math.abs(distance) <= height() && matchMedia("(prefers-reduced-motion: no-preference)").matches;
        cell.scrollIntoView({block: "center", behavior: smooth ? "smooth" : "instant"});
        remember();
    });
    grid.addEventListener("focusin", ({target}) => {
        if (!target.matches(".thumb-col:empty")) return;
        mount(target);
        target.firstChild.focus();
    });
    function failed(image) {
        const cell = image.closest(".thumb-col");
        if (!cell || !image.src || cell.querySelector(".gh-retry")) return;
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "gh-retry";
        retry.textContent = t("重試", "Retry");
        retry.setAttribute("aria-label", retry.textContent + " · " + image.alt);
        cell.append(retry);
        const src = image.src;
        const url = new URL(src);
        const thumbnail = !saved.filtered && url.origin === location.origin &&
            url.searchParams.get("w") === "160" && url.searchParams.has("c");
        function attempt() {
            if (document.hidden || !retry.isConnected || !grid.contains(image) ||
                window.frameElement?.hidden || owner.location.pathname !== location.pathname ||
                grid.dataset.bookId !== book || density.dataset.account !== user ||
                document.querySelector("nav.navigation")?.dataset.account !== account ||
                (image.src && image.src !== src) || !image.complete || image.naturalWidth) return;
            retry.remove();
            // WebKit can reuse a failed response for an unchanged URL.
            url.searchParams.set("retry", Date.now());
            if (thumbnail && user) url.searchParams.set("account", user);
            delete image.dataset.thumbnail;
            return url.href;
        }
        retry.onclick = () => {
            cell.firstChild.focus({preventScroll: true});
            retries.set(image, attempt);
            drain();
        };
        if (!thumbnail || !user || url.searchParams.has("retry")) return;
        const entries = performance.getEntriesByName(src, "resource");
        const status = entries[entries.length - 1]?.responseStatus;
        if (status >= 400 && status < 500) return;
        const epoch = retryEpoch;
        setTimeout(() => {
            if (retryEpoch !== epoch || !retry.isConnected) return;
            retries.set(image, attempt);
            drain();
        }, 800);
    }
    grid.addEventListener("error", (event) => failed(event.target), true);
    grid.querySelectorAll("img").forEach((image) => {
        if (image.src && image.complete && !image.naturalWidth) failed(image);
    });

    viewport.addEventListener("scroll", () => {
        settle();
        if (frame) return;
        frame = requestAnimationFrame(() => {
            frame = 0;
            drain();
            remember();
        });
    }, {passive: true});

    function persist() {
        if (owner.location.pathname !== location.pathname) return;
        remember();
        owner.history.replaceState({...owner.history.state, galleryScroll: positions}, "");
    }
    document.addEventListener("click", (event) => {
        if (event.target.closest("a[href]") && !grid.contains(event.target)) persist();
    }, true);
    if (owner === window) {
        window.addEventListener("pagehide", persist);
    } else {
        window.frameElement.capturePosition = () => {
            remember();
            return JSON.stringify({...positions, tab});
        };
    }
    window.addEventListener("pageshow", () => requestAnimationFrame(restore));
    render(true);
    if (positions.tab && positions.tab !== tab) {
        const buttons = bar.querySelectorAll("[role=group] button");
        const button = buttons[positions.tab === "saved" ? 1 : 0];
        if (button.disabled) {
            grid.addEventListener("gallery-saved-pages", () => button.click(), {once: true});
        } else {
            button.click();
        }
    }
    const resize = new ResizeObserver(() => {
        if (!grid.clientWidth || !height()) return;
        if (width !== grid.clientWidth || height() !== paneHeight) watch();
        restore();
    });
    if (root) resize.observe(root);
    resize.observe(hub);
};
