/* eslint-env es6 */
(function initPageFavoritePreview() {
    "use strict";

    const dialog = document.getElementById("favorite-preview");
    if (!dialog || !dialog.showModal || !window.AbortController) return;
    const find = (selector) => dialog.querySelector(selector);
    const stage = find(".fp-stage");
    const original = find("#fp-original");
    const retry = find("#fp-retry");
    const loading = find("#fp-loading");
    const film = find("#fp-film");
    const strip = film.firstElementChild;
    const cache = new Map();
    const pageName = (item) => dialog.dataset.page.replace("{n}", item.page);
    let pages = [];
    let index = 0;
    let sequence = 0;
    let drag;
    let offsets = [];

    // Keep only the current original and its immediate neighbours. Background
    // requests cache compressed blobs; decode only when that page is selected.
    function load(item) {
        if (cache.has(item)) return cache.get(item);
        const controller = new AbortController();
        const entry = {controller};
        entry.blob = fetch(item.original, {signal: controller.signal, cache: "no-store"})
            .then((response) => {
                if (!response.ok || response.redirected) throw new Error("Original unavailable");
                return response.blob();
            });
        cache.set(item, entry);
        return entry;
    }

    function release(item) {
        const entry = cache.get(item);
        entry.controller.abort();
        if (entry.url) URL.revokeObjectURL(entry.url);
        cache.delete(item);
    }

    // A single reader worker resamples the selected original. Neighbours remain
    // compressed. Terminate in-flight work on a new selection to bound memory.
    let worker;
    let cancelRender;
    let resizeTimer;
    function stopFilter() {
        if (worker) worker.terminate();
        worker = null;
        if (cancelRender) cancelRender(null);
        cancelRender = null;
    }

    async function renderFiltered(blob, label, id) {
        if (!window.Worker || !window.OffscreenCanvas || !dialog.dataset.worker ||
            !/^image\/(jpeg|png|avif|webp)$/.test(blob.type)) return null;
        try {
            if (!worker) {
                const url = new URL(dialog.dataset.worker, location.href);
                url.searchParams.set("layout", new URL(dialog.dataset.layout, location.href).search);
                url.searchParams.set("filter", new URL(dialog.dataset.filter, location.href).search);
                worker = new Worker(url);
            }
            const prefs = JSON.parse(localStorage.getItem("kthoomSettings") || "{}");
            const dpr = window.devicePixelRatio || 1;
            const view = {
                width: Math.max(1, Math.round(original.clientWidth * dpr)),
                height: Math.max(1, Math.round(original.clientHeight * dpr)),
                rotation: 0, fitMode: "fit", descreen: prefs.descreen !== false,
                algorithm: prefs.resampling || "auto", upscaleMode: prefs.upscaleMode || "best"
            };
            const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
                (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
            const limits = {edge: ios ? 4096 : 8192, pixels: 16777216};
            const result = await new Promise((resolve, reject) => {
                const timeout = setTimeout(() => reject(new Error("Preview timeout")), 15000);
                const finish = (value) => {
                    clearTimeout(timeout);
                    resolve(value);
                };
                cancelRender = finish;
                worker.onerror = () => reject(new Error("Preview renderer unavailable"));
                worker.onmessage = ({data}) => {
                    if (data.id === id && sequence === id) finish(data);
                    else data.bitmap?.close();
                };
                worker.postMessage({id, blob, view, limits, keys: {}, parallel: 1});
            });
            if (!result) return null;
            cancelRender = null;
            if (!result.bitmap) return null;
            const bitmap = result.bitmap;
            try {
                const canvas = document.createElement("canvas");
                canvas.setAttribute("role", "img");
                canvas.setAttribute("aria-label", label);
                canvas.width = bitmap.width;
                canvas.height = bitmap.height;
                canvas.getContext("2d").drawImage(bitmap, 0, 0);
                return canvas;
            } finally {
                bitmap.close();
            }
        } catch {
            if (sequence === id) stopFilter();
            return null;
        }
    }

    async function decodeOriginal(entry, label) {
        if (!entry.image) {
            const blob = await entry.blob;
            if (entry.controller.signal.aborted) return null;
            if (!entry.image) {
                entry.url = URL.createObjectURL(blob);
                entry.image = new Image();
                entry.image.alt = label;
                entry.image.draggable = false;
                entry.image.src = entry.url;
            }
        }
        await entry.image.decode();
        return entry.image;
    }

    async function display(item) {
        const token = ++sequence;
        if (cancelRender) stopFilter();
        const neighbours = [pages[index - 1], pages[index + 1]].filter(Boolean);
        for (const key of cache.keys()) {
            if (key !== item && !neighbours.includes(key)) release(key);
        }
        original.replaceChildren();
        retry.hidden = true;
        loading.hidden = false;
        try {
            const entry = load(item);
            const blob = await entry.blob;
            if (token !== sequence) return;
            const label = item.title + " · " + pageName(item);
            let image = await renderFiltered(blob, label, token);
            if (token !== sequence) return;
            if (!image) image = await decodeOriginal(entry, label);
            if (token !== sequence) return;
            original.replaceChildren(image);
            for (const page of neighbours) {
                const entry = load(page);
                entry.blob.catch(() => {
                    if (cache.get(page) === entry) release(page);
                });
            }
        } catch {
            if (token !== sequence) return;
            if (cache.has(item)) release(item);
            retry.hidden = false;
        } finally {
            if (token === sequence) loading.hidden = true;
        }
    }

    function thumbnail(i) {
        const item = pages[i];
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.index = i;
        button.style.left = offsets[i] + "px";
        button.style.width = offsets[i + 1] - offsets[i] - 8 + "px";
        button.setAttribute("aria-label", item.title + " · " + pageName(item));
        const img = new Image();
        img.alt = "";
        img.src = item.thumb;
        const number = document.createElement("span");
        number.textContent = item.page;
        button.append(img, number);
        button.addEventListener("click", () => navigate(i));
        return button;
    }

    // A full-width track preserves native momentum scrolling. Reuse visible
    // buttons so moving the strip does not restart thumbnail requests.
    function paintFilm() {
        if (!dialog.open || !film.clientWidth) return;
        const start = film.scrollLeft - 150;
        const end = film.scrollLeft + film.clientWidth + 150;
        let lo = 0;
        let hi = pages.length;
        while (lo < hi) {
            const mid = Math.floor((lo + hi) / 2);
            if (offsets[mid + 1] <= start) lo = mid + 1;
            else hi = mid;
        }
        const existing = new Map(Array.from(strip.children, (el) => [Number(el.dataset.index), el]));
        for (let i = lo; i < pages.length && offsets[i] < end; i++) {
            const button = existing.get(i) || thumbnail(i);
            button.setAttribute("aria-current", String(i === index));
            button.tabIndex = i === index ? 0 : -1;
            if (!button.parentNode) strip.append(button);
            existing.delete(i);
        }
        for (const button of existing.values()) button.remove();
    }

    function centerFilm() {
        film.scrollLeft = (offsets[index] + offsets[index + 1] - film.clientWidth) / 2;
        paintFilm();
    }

    function layoutFilm() {
        if (!dialog.open) return;
        offsets = [12];
        for (const page of pages) offsets.push(offsets[offsets.length - 1] + (page.wide ? 128 : 72));
        strip.style.width = offsets[pages.length] + 4 + "px";
        centerFilm();
    }

    function navigate(next) {
        if (!pages.length) return;
        index = (next + pages.length) % pages.length;
        const item = pages[index];
        find("#fp-prev").disabled = pages.length === 1;
        find("#fp-next").disabled = pages.length === 1;
        find("#fp-count").textContent = (index + 1) + " / " + pages.length;
        find("#fp-title strong").textContent = item.title;
        find("#fp-title span").textContent = pageName(item);
        find(".fp-source small").textContent = item.author;
        find("#fp-reader").href = item.reader;
        find("#fp-gallery").href = item.gallery;
        const resume = find("#fp-resume");
        resume.dataset.resumeKey = item.book + ":" + item.format;
        resume.dataset.currentPage = item.page;
        window.PageFavoriteGallery.updateResume(resume);
        centerFilm();
        display(item);
    }

    function open(list, item) {
        const next = list.indexOf(item);
        if (next < 0) return;
        pages = list;
        index = next;
        dialog.showModal();
        layoutFilm();
        navigate(index);
    }

    function close() {
        ++sequence;
        stopFilter();
        clearTimeout(resizeTimer);
        drag = null;
        original.replaceChildren();
        strip.replaceChildren();
        pages = [];
        offsets = [];
        for (const item of cache.keys()) release(item);
        dialog.close();
    }

    find("#fp-prev").addEventListener("click", () => navigate(index - 1));
    find("#fp-next").addEventListener("click", () => navigate(index + 1));
    find("#fp-remove").addEventListener("click", () => {
        const item = pages[index];
        close();
        window.PageFavoriteGallery.remove(item);
    });
    retry.addEventListener("click", () => display(pages[index]));
    dialog.querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", close));
    dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        close();
    });
    window.addEventListener("keydown", (event) => {
        if (!dialog.open || event.altKey || event.ctrlKey || event.metaKey) return;
        const actions = {ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: pages.length - 1};
        if (!(event.key in actions)) return;
        event.preventDefault();
        event.stopPropagation();
        navigate(actions[event.key]);
    });
    stage.addEventListener("pointerdown", (event) => {
        drag = null;
        if (!event.isPrimary || event.pointerType === "mouse" || event.target.closest("button")) return;
        drag = event;
        stage.setPointerCapture(event.pointerId);
    });
    stage.addEventListener("pointerup", (event) => {
        if (event.pointerId !== drag?.pointerId) return;
        const dx = event.clientX - drag.clientX;
        const dy = event.clientY - drag.clientY;
        drag = null;
        if (Math.abs(dx) > 44 && Math.abs(dx) > Math.abs(dy) * 1.5) navigate(index - Math.sign(dx));
    });
    stage.addEventListener("pointercancel", () => {
        drag = null;
    });
    film.addEventListener("scroll", paintFilm, {passive: true});
    window.addEventListener("resize", () => {
        if (!dialog.open) return;
        layoutFilm();
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(() => {
            if (dialog.open && original.querySelector("canvas")) display(pages[index]);
        }, 160);
    });
    window.addEventListener("pagehide", close);
    window.FavoritePreview = {open};
}());
