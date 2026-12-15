/* eslint-env es6 */
/* global calibre, settings, getElem, totalImages, currentImage, pageQueue, readerNavigation,
          readerToolbar, pageDisplayUpdate, toggleReaderControls, kthoomRenderStats */
/* exported createSpreadControls, spreadIndices */

// The server uses printed (one-based) page numbers. Each cut starts a fresh
// sequence of pairs, leaving a singleton if the preceding segment is odd.
function spreadIndices(index, count, rule, direction) {
    "use strict";
    let start = rule ? rule.first - 1 : (direction ? 0 : 1);
    let end = count;
    if (rule) {
        for (const page of rule.cuts) {
            if (page > index + 1) {
                end = Math.min(count, page - 1);
                break;
            }
            start = page - 1;
        }
    }
    if (index < start) return [index];
    const base = index - ((index - start) % 2);
    return base + 1 < end ? [base, base + 1] : [base];
}

function createSpreadControls() {
    "use strict";
    const config = calibre.spreadConfig;
    const trigger = getElem("reader-adjust");
    const dialog = getElem("reader-pair-dialog");
    const choices = getElem("reader-pair-choices");
    const cards = Array.from(choices.children);
    const film = getElem("reader-pair-film");
    const strip = getElem("reader-pair-strip");
    const local = getElem("reader-pair-local");
    const apply = getElem("reader-pair-apply");
    const cancel = getElem("reader-pair-cancel");
    const note = getElem("reader-pair-note");
    const error = getElem("reader-pair-error");
    const reset = getElem("reader-pair-reset");
    const settingsError = getElem("reader-pair-settings-error");
    const toast = getElem("reader-pair-toast");
    const undo = getElem("reader-pair-undo");
    const wholeLabel = apply.textContent;
    const text = dialog.dataset;
    let rule = config ? config.rule : null;
    let previous = null;
    let saving = false;
    let timer;
    let anchor;
    let selected;
    let localRule;

    function sync() {
        trigger.hidden = settings.pageDisplay !== 2 || totalImages < 2;
        trigger.classList.toggle("corrected", !!rule);
        trigger.disabled = saving;
        reset.disabled = saving || !rule;
        undo.disabled = saving;
        if (trigger.hidden) toast.hidden = true;
    }

    function feedback(message, reversible) {
        clearTimeout(timer);
        toast.querySelector("span").textContent = message;
        undo.hidden = !reversible;
        toast.hidden = false;
        timer = setTimeout(() => {
            toast.hidden = true;
        }, 5500);
    }

    async function save(next, source) {
        if (saving) return;
        saving = true;
        sync();
        apply.disabled = local.disabled = cancel.disabled = true;
        error.textContent = settingsError.textContent = "";
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        try {
            if (config) {
                const response = await fetch(config.url, {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRFToken": document.querySelector("input[name=csrf_token]").value
                    },
                    body: JSON.stringify({revision: config.revision, rule: next}),
                    signal: controller.signal
                });
                if (!response.ok) throw new Error(String(response.status));
                const result = await response.json();
                if (!result.revision) throw new Error("Missing revision");
                config.revision = result.revision;
            }
        } catch (err) {
            const message = err.message === "409" ? text.stale : text.failed;
            if (source === reset) settingsError.textContent = message;
            else if (dialog.open) error.textContent = message;
            else feedback(message, false);
            return;
        } finally {
            clearTimeout(timeout);
            saving = false;
            apply.disabled = local.disabled = cancel.disabled = false;
            sync();
        }
        previous = rule;
        rule = next;
        if (dialog.open) dialog.close();
        if (source === reset) getElem("settings-modal").querySelector(".closer").click();
        sync();
        // Keep currentImage as the anchor. A new jump here would change
        // both the bookmark and the UI-12 return stack.
        pageDisplayUpdate();
        getElem("mainContent").focus({preventScroll: true});
        toggleReaderControls(true);
        feedback(source === undo ? text.undo : (rule ? text.applied : text.reset), source !== undo);
    }

    function pages(candidate) {
        return spreadIndices(anchor, totalImages, candidate, settings.direction);
    }

    function tile(i) {
        const item = document.createElement("span");
        item.className = "pair-tile";
        const number = document.createElement("b");
        number.textContent = i + 1;
        const img = document.createElement("img");
        img.alt = "";
        img.dataset.index = i;
        img.hidden = true;
        img.onload = () => {
            img.hidden = false;
        };
        item.append(img, number);
        return item;
    }

    async function loadThumbnails(container) {
        const index = await pageQueue.getThumbnailIndex();
        if (!dialog.open || container.hidden) return;
        for (const img of container.querySelectorAll("img:not([src])")) {
            const i = Number(img.dataset.index);
            const url = pageQueue.thumbnailUrl(index, i);
            if (url) {
                img.onerror = () => {
                    img.onerror = null;
                    if (dialog.open && !container.hidden && img.isConnected) pageQueue.previewThumbnail(i, img);
                };
                img.src = url;
            } else {
                pageQueue.previewThumbnail(i, img);
            }
        }
    }

    function ordered(indices) {
        return settings.direction ? indices.slice().reverse() : indices;
    }

    function choose(card) {
        selected = card;
        for (const option of cards) option.setAttribute("aria-pressed", String(option === card));
        const group = pages({first: Number(card.dataset.pairStart), cuts: []});
        const same = card.classList.contains("current");
        // Starting at the alternate pair breaks the previous spread. Only
        // retain cuts preceding this point; the preview explains the scope.
        const from = group[0] + 1;
        local.hidden = same || group.length !== 2 || from <= 1;
        const old = rule || {first: settings.direction ? 1 : 2, cuts: []};
        localRule = {first: old.first, cuts: old.cuts.filter((n) => n < from).concat(from)};
        apply.disabled = same && !(rule && rule.cuts.length);
        note.textContent = text.anchor.replace("%s", anchor + 1);
        card.focus({preventScroll: true});
    }

    function previewLocal() {
        choices.hidden = local.hidden = true;
        film.hidden = false;
        const start = Math.max(0, Math.min(totalImages - 6, anchor - 3));
        const indices = Array.from({length: Math.min(6, totalImages)}, (_, i) => start + i);
        strip.replaceChildren(...ordered(indices).map(tile));
        loadThumbnails(film);
        highlight(true);
    }

    function highlight(corrected) {
        const group = pages(corrected ? localRule : rule);
        const from = localRule.cuts[localRule.cuts.length - 1];
        apply.textContent = text.local.replace("%s", from);
        note.textContent = corrected ? text.solo.replace("%s", from - 1) : text.current;
        if (corrected && rule && rule.cuts.some((n) => n >= from)) note.textContent += " " + text.scope;
        for (const item of strip.children) {
            const i = Number(item.querySelector("img").dataset.index);
            item.classList.toggle("selected", group.includes(i));
            item.classList.toggle("anchor", i === anchor);
        }
        apply.disabled = !corrected;
        const before = corrected ? from <= anchor : from > anchor;
        const left = settings.direction ? !before : before;
        film.firstElementChild.disabled = left;
        film.lastElementChild.disabled = !left;
        (left ? film.lastElementChild : film.firstElementChild).focus({preventScroll: true});
    }

    function open() {
        if (trigger.hidden || saving || dialog.open || !pageQueue || readerNavigation.active() ||
            readerToolbar.active() || getElem("main").inert || getElem("sidebar").classList.contains("open") ||
            kthoomRenderStats.committedPage !== currentImage) return;
        anchor = currentImage;
        choices.hidden = false;
        toast.hidden = film.hidden = true;
        error.textContent = "";
        apply.textContent = wholeLabel;
        const current = pages(rule);
        const alternatives = cards.map((card) => {
            const group = pages({first: Number(card.dataset.pairStart), cuts: []});
            card.querySelector(".pair-images").replaceChildren(...ordered(group).map(tile));
            card.querySelector("strong").textContent = text.pages.replace("%s", group.map((n) => n + 1).join("–"));
            card.classList.toggle("current", group.join() === current.join());
            return {card, start: group[0]};
        });
        alternatives.sort((a, b) => settings.direction ? b.start - a.start : a.start - b.start);
        choices.replaceChildren(...alternatives.map((item) => item.card));
        dialog.showModal();
        choose(cards.find((card) => !card.classList.contains("current")));
        toggleReaderControls(true);
        loadThumbnails(choices);
    }

    function handleKey(event) {
        if (dialog.open) {
            if (!saving && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
                event.preventDefault();
                const container = film.hidden ? choices : film;
                (event.key === "ArrowLeft" ? container.firstElementChild : container.lastElementChild).click();
            }
            return true;
        }
        if (event.key !== "p" && event.key !== "P") return false;
        if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey ||
            event.target.closest("input, select, textarea, [contenteditable]") || trigger.hidden) return false;
        event.preventDefault();
        if (!event.repeat) open();
        return true;
    }

    trigger.addEventListener("click", open);
    cards.forEach((card) => card.addEventListener("click", () => {
        if (!saving) choose(card);
    }));
    local.addEventListener("click", previewLocal);
    film.querySelectorAll("button").forEach((button) => {
        button.addEventListener("click", () => {
            if (!saving) highlight(apply.disabled);
        });
    });
    apply.addEventListener("click", () => save(film.hidden ?
        {first: Number(selected.dataset.pairStart), cuts: []} : localRule, apply));
    reset.addEventListener("click", () => save(null, reset));
    undo.addEventListener("click", () => save(previous, undo));
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", (event) => {
        if (saving) event.preventDefault();
    });
    dialog.addEventListener("close", () => {
        pageQueue.clearPreviews();
        if (!saving) toggleReaderControls(true);
    });
    if (!("closedBy" in dialog)) {
        dialog.addEventListener("click", (event) => {
            if (saving || event.target !== dialog) return;
            const rect = dialog.getBoundingClientRect();
            if (event.clientX < rect.left || event.clientX > rect.right ||
                event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
        });
    }
    return {sync, handleKey, active: () => dialog.open, rule: () => rule};
}
