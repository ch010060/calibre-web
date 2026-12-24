/* eslint-env es2021 */
window.initGalleryScroll = function(grid, meta, bar, t) {
    "use strict";
    if (!window.IntersectionObserver || !window.ResizeObserver) return;
    const pages = grid.galleryPages;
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

    const book = grid.dataset.bookId;
    const account = document.querySelector("nav.navigation")?.dataset.account;
    // Immersive navigation recreates the gallery frame when going back a book.
    const owner = window.frameElement && window.parent.CalibreImmersive?.owns(window) ? window.parent : window;
    const previous = window.frameElement?.savedPosition || owner.history.state?.galleryScroll;
    const positions = previous?.book === book && previous.account === account ? previous : {book, account};
    const mode = () => saved.filtered ? "saved" : "all";
    let tab = mode();
    let observer, step, width, paneHeight, frame;
    let moved = false;
    const cells = grid.children;

    // Preserve the original first batch for reader prefetch. Only the nearby
    // slots beyond it need links, stars, listeners and decoded thumbnails.
    function mount(cell) {
        if (cell.firstChild) return;
        const fragment = pages.build(Number(cell.dataset.index), 0, 1);
        saved.decorate(fragment);
        cell.removeAttribute("tabindex");
        cell.append(...fragment.firstChild.childNodes);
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
            fragment.append(cell);
            observer.observe(cell);
        }
        grid.append(fragment);
        end.hidden = cells.length < pages.length() || cells.length <= pages.batch;
    }

    function watch() {
        observer?.disconnect();
        width = grid.clientWidth;
        paneHeight = height();
        const narrow = getComputedStyle(grid).gridTemplateColumns.split(" ").length <= 3;
        step = narrow ? 12 : 21;
        const margin = Math.round(paneHeight * (narrow ? 1 : 1.5));
        observer = new IntersectionObserver((entries, source) => {
            if (source !== observer) return;
            for (const {target, isIntersecting, boundingClientRect} of entries) {
                if (!grid.contains(target)) continue;
                if (isIntersecting) {
                    if (moved || boundingClientRect.top < top() + height()) mount(target);
                    if (target === grid.lastElementChild && cells.length < pages.length() &&
                        (moved || grid.getBoundingClientRect().bottom <= top() + height())) {
                        extend(cells.length + step);
                    }
                } else if (target.dataset.index && target.firstChild && !target.contains(document.activeElement)) {
                    target.replaceChildren();
                    target.tabIndex = 0;
                }
            }
        }, {root, rootMargin: margin + "px 0px"});
        for (let i = pages.batch - 1; i < cells.length; i++) observer.observe(cells[i]);
    }

    // Store a visible page and its offset, independent of reading progress.
    function remember() {
        if (!cells.length || !grid.clientWidth || width !== grid.clientWidth) return;
        const y = top() + bar.offsetHeight;
        if (!scroll() || grid.getBoundingClientRect().top > y) {
            positions[tab] = {scroll: scroll()};
            return;
        }
        // Even a fast fling through unmounted slots has an unambiguous row.
        let lo = 0;
        let hi = cells.length;
        while (lo < hi) {
            const mid = Math.floor((lo + hi) / 2);
            if (cells[mid].getBoundingClientRect().bottom > y) hi = mid;
            else lo = mid + 1;
        }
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
        moved = true;
        // Reserve a full screen below the anchor before setting scrollTop.
        // On tall tablets 28 slots can be less than one viewport.
        extend(target + (4 * step));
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
            const cards = pages.build(1, 8);
            saved.decorate(cards);
            grid.replaceChildren(cards);
        }
        moved = false;
        all.textContent = t("全部頁面", "All pages") + (pages.count() ? " " + pages.count() : "");
        end.hidden = true;
        watch();
        if (switching && !positions[tab]) {
            viewport.scrollBy(0, Math.min(0, grid.getBoundingClientRect().top - top() - bar.offsetHeight));
        } else {
            restore();
        }
    }

    pages.render = () => render(false);
    grid.addEventListener("gallery-locate", () => {
        const page = Number(grid.dataset.position);
        if (!page || page > pages.count()) return;
        if (saved.filtered) all.click();
        moved = true;
        extend(page + (2 * step));
        const cell = cells[page - 1];
        mount(cell);
        cell.firstChild.focus({preventScroll: true});
        cell.scrollIntoView({block: "center"});
        remember();
    });
    grid.addEventListener("focusin", ({target}) => {
        if (!target.matches(".thumb-col:empty")) return;
        mount(target);
        target.firstChild.focus();
    });
    function failed(image) {
        const cell = image.closest(".thumb-col");
        if (!cell || cell.querySelector(".gh-retry")) return;
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "gh-retry";
        retry.textContent = t("重試", "Retry");
        retry.setAttribute("aria-label", retry.textContent + " · " + image.alt);
        retry.onclick = () => {
            retry.remove();
            cell.firstChild.focus({preventScroll: true});
            image.src = image.src;
        };
        cell.append(retry);
    }
    grid.addEventListener("error", (event) => failed(event.target), true);
    grid.querySelectorAll("img").forEach((image) => {
        if (image.complete && !image.naturalWidth) failed(image);
    });

    viewport.addEventListener("scroll", () => {
        if (frame) return;
        frame = requestAnimationFrame(() => {
            frame = 0;
            if (!moved && scroll() > 0) {
                moved = true;
                // The last row may already have been inside the initial margin.
                if (cells.length >= pages.batch) watch();
            }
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
    resize.observe(meta.querySelector("#gallery-hub"));
};
