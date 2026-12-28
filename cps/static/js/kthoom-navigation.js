/* eslint-env es6 */
/* global getElem, settings, totalImages, pageQueue, currentImage:true, getSpreadIndices,
          readingPoint, pageDisplayUpdate, createReaderControls, toggleReaderControls */
/* exported createReaderNavigation */

// Controls use 1-based page numbers. Only a confirmed jump touches the render queue.
function createReaderNavigation() {
    "use strict";
    const nav = getElem("reader-navigation");
    const back = getElem("reader-jump-back");
    const opener = getElem("reader-page");
    const range = getElem("reader-seek");
    const preview = getElem("reader-preview");
    const strip = getElem("reader-filmstrip");
    const form = getElem("reader-exact");
    const backdrop = getElem("reader-dismiss");
    const input = getElem("reader-page-input");
    const prev = getElem("reader-step-prev");
    const next = getElem("reader-step-next");
    const timeline = getElem("reader-timeline");
    const history = [];
    window.readerControls = createReaderControls();
    let shown = 0;
    let pending = null;
    let pointer = null;
    let mode = "";
    let candidate = 0;
    let frameTimer;
    let neighborTimer;
    let lastPreview = 0;

    function updateBack() {
        back.hidden = !history.length;
        if (history.length) {
            back.dataset.page = history[history.length - 1].page;
            back.title = back.dataset.label.replace("{page}", back.dataset.page);
            back.setAttribute("aria-label", back.title);
            back.querySelector("span").textContent = back.title;
        }
    }

    function active() {
        return !!mode || pointer !== null;
    }

    function dismiss(focus = false) {
        clearTimeout(frameTimer);
        clearTimeout(neighborTimer);
        pointer = null;
        mode = "";
        preview.hidden = form.hidden = backdrop.hidden = true;
        strip.replaceChildren();
        opener.setAttribute("aria-expanded", "false");
        range.value = shown;
        updateBack();
        if (focus) getElem("mainContent").focus({preventScroll: true});
        toggleReaderControls(true);
    }

    function jump(page, returning = false) {
        if (!pageQueue || !Number.isInteger(page) || page < 1 || page > totalImages) return;
        dismiss(true);
        if (!returning && shown === page && currentImage === page - 1) return;
        // The TOC can rescue a slow or damaged initial page before any canvas
        // has committed. There is then no previous page to return to.
        pending = shown ? {page, returning, point: readingPoint} : null;
        currentImage = page - 1;
        pageDisplayUpdate();
    }

    function commit(index) {
        const page = index + 1;
        // A slow, failed or superseded request is never a return destination.
        const jumped = pending && page === pending.page;
        let returnPoint;
        if (jumped) {
            if (pending.returning) {
                // A retry or resize may have superseded the first render request.
                returnPoint = history.pop().point;
            } else if (!getSpreadIndices(index).includes(shown - 1)) {
                history.push({page: shown, point: pending.point});
            }
        }
        pending = null;
        shown = page;
        nav.hidden = opener.disabled = false;
        // An older render can finish mid-drag. Do not move the track or
        // overwrite a newer preview until its pointer is released.
        if (!active()) updateBack();
        range.max = input.max = totalImages;
        range.disabled = totalImages === 1;
        if (!active()) range.value = shown;
        timeline.dir = strip.dir = settings.direction ? "rtl" : "ltr";
        form.firstElementChild.dir = timeline.dir;
        getElem("reader-total").textContent = totalImages;
        const fraction = (page - 1) / Math.max(1, totalImages - 1);
        timeline.style.setProperty("--read", (fraction * 100) + "%");
        if (jumped) toggleReaderControls(true);
        return returnPoint;
    }

    function goBack() {
        if (history.length) jump(history[history.length - 1].page, true);
    }

    async function loadImages(neighbors) {
        const index = await pageQueue.getThumbnailIndex();
        // Look up only still-visible tiles after the shared index resolves.
        const selector = neighbors ? "img:not([src])" : ".selected img:not([src])";
        strip.querySelectorAll(selector).forEach((img) => {
            const url = pageQueue.thumbnailUrl(index, Number(img.dataset.page) - 1);
            if (url) img.src = url;
        });
    }

    function show(page, kind) {
        if (page === candidate && mode === kind) return;
        candidate = page;
        const changed = mode !== kind;
        mode = kind;
        toggleReaderControls(true);
        range.value = page;
        preview.className = kind;
        preview.hidden = false;
        form.hidden = backdrop.hidden = kind !== "exact";
        opener.setAttribute("aria-expanded", String(!form.hidden));
        prev.disabled = page === 1;
        next.disabled = page === totalImages;

        // Throttle (not debounce) the centre tile so continuous drags still
        // update. Only fetch the rest of the strip when the pointer settles.
        clearTimeout(frameTimer);
        clearTimeout(neighborTimer);
        const wait = changed ? 0 : 65 - (performance.now() - lastPreview);
        if (wait > 0) {
            frameTimer = setTimeout(() => drawTiles(page, kind), wait);
        } else {
            drawTiles(page, kind);
        }
    }

    function drawTiles(page, kind) {
        lastPreview = performance.now();
        const width = nav.clientWidth;
        const portraitTouch = matchMedia("(any-pointer: coarse) and (orientation: portrait)").matches;
        const slots = width < 560 ? 3 : portraitTouch ? 5 : 7;
        const count = kind === "drag" ? Math.min(slots, totalImages) : 1;
        const first = Math.max(1, Math.min(page - Math.floor(count / 2), totalImages - count + 1));
        const tiles = [];
        for (let i = first; i < first + count; i++) {
            let tile = strip.querySelector(`[data-tile="${i}"]`);
            if (!tile) {
                tile = document.createElement("div");
                tile.dataset.tile = i;
                const img = document.createElement("img");
                img.alt = "";
                img.dataset.page = i;
                img.decoding = "async";
                img.fetchPriority = "low";
                img.onload = () => img.classList.add("loaded");
                tile.append(img, document.createElement("span"));
            }
            tile.classList.toggle("selected", i === page);
            tile.lastElementChild.textContent = (i === page ? preview.dataset.label + " " : "") + i;
            tiles.push(tile);
        }
        strip.replaceChildren(...tiles);
        if (kind === "hover" || kind === "keyboard") {
            const rect = range.getBoundingClientRect();
            const ratio = (page - 1) / Math.max(1, totalImages - 1);
            const x = rect.left - nav.getBoundingClientRect().left + 10 +
                ((rect.width - 20) * (settings.direction ? 1 - ratio : ratio));
            preview.style.setProperty("--anchor", x + "px");
        }
        loadImages(false);
        if (count > 1) neighborTimer = setTimeout(() => loadImages(true), 85);
    }

    function pageAt(event) {
        const rect = range.getBoundingClientRect();
        // The native thumb is 20px wide and its centre stops 10px from either edge.
        const fraction = Math.max(0, Math.min(1, (event.clientX - rect.left - 10) / (rect.width - 20)));
        return 1 + Math.round((settings.direction ? 1 - fraction : fraction) * (totalImages - 1));
    }

    range.addEventListener("pointerdown", (event) => {
        if (!event.isPrimary || event.button !== 0 || range.disabled) return;
        event.preventDefault();
        pointer = event.pointerId;
        range.setPointerCapture(pointer);
        show(pageAt(event), "drag");
    });
    range.addEventListener("pointermove", (event) => {
        if (range.disabled) return;
        if (pointer === event.pointerId) {
            if (event.clientY < range.getBoundingClientRect().top - 70) {
                dismiss(true);
            } else {
                show(pageAt(event), "drag");
            }
        } else if (pointer === null && event.pointerType === "mouse" && !event.buttons && form.hidden) {
            show(pageAt(event), "hover");
        }
    });
    range.addEventListener("pointerleave", () => {
        if (mode === "hover") dismiss();
    });
    range.addEventListener("pointerup", (event) => {
        if (pointer === event.pointerId) jump(pageAt(event));
    });
    function cancelPointer(event) {
        if (pointer === event.pointerId) dismiss(true);
    }
    range.addEventListener("pointercancel", cancelPointer);
    range.addEventListener("lostpointercapture", cancelPointer);
    range.addEventListener("input", () => {
        // Native range drags can still emit input after a touch cancellation.
        // Only a focused, non-pointer edit may begin a keyboard preview.
        if (pointer !== null || document.activeElement !== range) {
            range.value = mode ? candidate : shown;
            return;
        }
        show(Number(range.value), "keyboard");
    });
    range.addEventListener("blur", () => {
        if (mode === "keyboard") dismiss();
    });
    back.addEventListener("click", goBack);
    const reveal = getElem("reader-reveal");
    reveal.addEventListener("pointerdown", (event) => event.preventDefault());
    reveal.addEventListener("click", () => toggleReaderControls(true));
    backdrop.addEventListener("click", () => dismiss(true));
    opener.addEventListener("click", () => {
        if (!form.hidden) return dismiss(true);
        if (getElem("sidebar").classList.contains("open")) getElem("slider").click();
        input.value = shown;
        show(shown, "exact");
        input.focus({preventScroll: true});
        input.select();
    });
    input.addEventListener("input", () => {
        if (input.validity.valid) show(input.valueAsNumber, "exact");
    });
    function step(delta) {
        input.value = Number(range.value) + delta;
        show(input.valueAsNumber, "exact");
    }
    prev.addEventListener("click", () => step(-1));
    next.addEventListener("click", () => step(1));
    form.addEventListener("submit", (event) => {
        event.preventDefault();
        jump(input.valueAsNumber);
    });
    getElem("reader-cancel").addEventListener("click", () => dismiss(true));
    document.addEventListener("pointerdown", (event) => {
        if (active() && !nav.contains(event.target) && event.target !== opener) dismiss();
    }, true);
    window.addEventListener("blur", () => {
        if (active()) dismiss();
    });
    window.addEventListener("resize", () => {
        if (active() && mode !== "exact") dismiss();
    });

    function handleKey(event) {
        if (event.isComposing || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return false;
        if (event.key === "Escape" && active()) {
            dismiss(true);
        } else if (event.key === "Enter" && event.target === range) {
            jump(Number(range.value));
        } else if (event.key === "Backspace" && history.length &&
                   !event.target.closest("input, select, textarea, [contenteditable], #settings-modal")) {
            if (!event.repeat) goBack();
        } else {
            return false;
        }
        event.preventDefault();
        return true;
    }

    return {active, jump, commit, handleKey};
}
