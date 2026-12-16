/* eslint-env es6 */
(function () {
    "use strict";
    const template = document.getElementById("cover-editor");
    if (!template) return;
    const config = template.dataset;
    const account = Number(config.account);
    const home = document.getElementById("ph-content");
    const library = document.querySelector(".library-results");
    const manual = document.querySelector(".manual-cover-adjust");

    // Use the physical screen for the preference bucket, and the actual shelf
    // for layout. Rotating a tablet or opening the sidebar must not switch profiles.
    function deviceType() {
        const shortSide = Math.min(screen.width, screen.height);
        const touch = matchMedia("(pointer: coarse)").matches;
        if (/iPad/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1)) {
            return "tablet";
        }
        if (/iPhone|iPod/.test(navigator.userAgent)) return "phone";
        if (touch || /Android/.test(navigator.userAgent)) return shortSide < 600 ? "phone" : "tablet";
        return "desktop";
    }

    const device = deviceType();
    const channel = "cover-size." + account + "." + device;
    function valid(value) {
        return Number.isInteger(value) && (value === 0 || (value >= 112 && value <= 4096));
    }
    const saved = JSON.parse(config.sizes)[device];
    let width;
    if (valid(saved)) width = saved;
    let sizing;
    let preview;
    let custom;
    let saving = false;
    let paintHome;
    let trigger;
    let grid;
    let revision = 0;

    function measure() {
        const content = home || library || manual.closest(".manual-shelf");
        const style = getComputedStyle(content);
        const space = content.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        const w = content.clientWidth;
        const standard = w >= 1910 ? 7 : w >= 1620 ? 6 : w > 1130 ? 5 : w > 755 ? 4 : w > 555 ? 3 : 2;
        const legacy = config.legacy === "large" ? Math.max(2, standard - 1) :
            config.legacy === "compact" && w > 940 ? standard + 1 : standard;
        const min = Math.max(2, standard - 1);
        // A compact slot requires a 112px cover and at least 8px between books.
        const max = Math.max(min, Math.min(12, standard + 5, Math.floor((space + 8) / 120)));
        const normalGap = Math.min(26, Math.max(14, innerWidth * 0.015));
        const options = [];
        for (let n = min; n <= max; n++) {
            const gap = n <= standard ? normalGap :
                Math.max(8, Math.min(16, Math.floor(space / n * 0.085), Math.floor((space - (112 * n)) / (n - 1))));
            const width = Math.round(((space + gap) / n) - gap);
            options.push({n, gap, width});
        }
        return {min, max, options, legacy, standard, normalGap, space};
    }

    function choice(width) {
        const {options, legacy, standard} = sizing;
        if (typeof width === "undefined") {
            const {normalGap: gap, space} = sizing;
            return {n: legacy, gap, width: Math.round(((space + gap) / legacy) - gap)};
        }
        if (!width) return options[standard - sizing.min] || options[0];
        return options.reduce((best, item) =>
            Math.abs(item.width - width) < Math.abs(best.width - width) ? item : best);
    }

    function editor(onChange) {
        // An untouched editor follows updates from other tabs. A local draft
        // remains independent until the reader applies it or cancels.
        let draft;
        const selected = () => typeof draft === "undefined" ? width : draft;
        const element = template.content.firstElementChild.cloneNode(true);
        const range = element.querySelector("input");
        const [minus, plus, reset, cancel, apply] = element.querySelectorAll("button");
        const scope = element.querySelector(".cover-scope");
        scope.textContent = scope.textContent.replace("{device}", config[device]);

        function update() {
            const item = choice(selected());
            range.min = sizing.min;
            range.max = sizing.max;
            range.value = item.n;
            range.disabled = sizing.min === sizing.max;
            minus.disabled = item.n <= sizing.min;
            plus.disabled = item.n >= sizing.max;
            const label = config.columns.replace("{n}", item.n);
            range.setAttribute("aria-valuetext", label);
            element.querySelector("strong").textContent = label;
            element.querySelector("small").textContent = config[device] + " · " + config.width.replace("{n}", item.width);
        }

        function change(next) {
            draft = next;
            update();
            onChange(next);
        }
        function select(n) {
            const item = sizing.options[n - sizing.min];
            change(Math.max(112, Math.min(4096, item.width)));
        }
        range.oninput = () => select(Number(range.value));
        minus.onclick = () => select(Number(range.value) - 1);
        plus.onclick = () => select(Number(range.value) + 1);
        reset.onclick = () => change(0);
        update();
        return {element, cancel, apply, range, update, change, selected};
    }

    // On a background tab, keep the first book in view when another page saves.
    function anchor() {
        if (!grid?.offsetWidth) return;
        const pane = grid.closest(".col-sm-10");
        if (!pane || pane.scrollTop < 1) return;
        const top = pane.getBoundingClientRect().top + (library?.querySelector(".library-toolbar")?.offsetHeight || 0);
        const book = Array.from(grid.children).find((el) => el.getBoundingClientRect().bottom > top);
        if (!book) return;
        const before = book.getBoundingClientRect().top;
        return () => {
            pane.scrollTop += book.getBoundingClientRect().top - before;
        };
    }

    function paint() {
        const item = choice(preview ? preview.selected() : width);
        trigger.querySelector("span").textContent = config.columns.replace("{n}", item.n);
        if (home) {
            paintHome(item);
        } else {
            grid.style.setProperty("--cover-count", item.n);
            grid.style.setProperty("--cover-gap", item.gap + "px");
            grid.dataset.coverSize = item.width < 156 ? "tiny" : item.width < 205 ? "compact" : "standard";
            grid.removeAttribute("data-cover-pending");
        }
    }

    function receive(next) {
        if (typeof next !== "undefined" && !valid(next)) return;
        revision++;
        if (width === next) return;
        const restore = anchor();
        width = next;
        preview?.update();
        if (custom?.element.isConnected) custom.update();
        if (trigger?.isConnected && !trigger.hidden) paint();
        restore?.();
    }

    // Only successful commits are broadcast. Storage is an event transport,
    // never the source of truth for a different account or a subsequent page.
    function publish(next) {
        receive(next);
        try {
            localStorage.setItem(channel, String(next));
            localStorage.removeItem(channel);
        } catch {
            // Storage can be restricted. The server still holds the preference.
        }
    }
    window.addEventListener("storage", (event) => {
        if (event.key === channel && event.newValue !== null) receive(Number(event.newValue));
    });

    async function request(action, args) {
        const response = await fetch(config.action, {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-CSRFToken": config.token},
            body: JSON.stringify({action, account, ...args})
        });
        if (response.redirected || !response.ok) throw new Error("Cover preference request failed");
        return response.json();
    }
    window.addEventListener("pageshow", async (event) => {
        if (!event.persisted || home) return;
        const previous = revision;
        try {
            const result = await request("sizes");
            if (previous === revision) receive(result.sizes[device]);
        } catch {
            // Keep the last rendered layout if the tab was restored offline.
        }
    });

    function close(focus = true) {
        if (!preview || saving) return;
        preview.element.remove();
        preview = null;
        trigger.setAttribute("aria-expanded", "false");
        if (focus) trigger.focus({preventScroll: true});
        paint();
    }

    function insertPanel() {
        const parent = home ? trigger.closest(".ph-heading") : trigger.parentElement;
        if (manual) manual.append(preview.element);
        else parent.after(preview.element);
    }

    function toggle() {
        if (preview) return close();
        const current = editor(paint);
        preview = current;
        current.element.id = "cover-adjust";
        current.cancel.onclick = () => close();
        current.apply.onclick = async () => {
            const next = current.selected();
            if (saving || next === width) return close();
            saving = true;
            current.element.inert = true;
            try {
                await request("size", {device, width: next});
                publish(next);
                saving = false;
                close(!trigger.hidden);
            } catch {
                current.element.inert = false;
                saving = false;
                const error = current.element.querySelector(".cover-error");
                if (home) paintHome(null, error.textContent);
                else error.hidden = false;
            }
        };
        insertPanel();
        trigger.setAttribute("aria-expanded", "true");
        current.range.focus({preventScroll: true});
    }

    function mount() {
        if (!trigger) return;
        trigger.hidden = false;
        trigger.onclick = toggle;
        trigger.setAttribute("aria-expanded", String(!!preview));
        if (preview && !preview.element.isConnected) insertPanel();
        sizing = measure();
        preview?.update();
        if (custom?.element.isConnected) custom.update();
        paint();
    }

    function mountGrid() {
        grid = document.getElementById("row-grid");
        trigger = document.querySelector(".library-adjust .ph-count, .manual-cover-adjust .ph-count");
        if (!grid || !trigger) return;
        if (grid.hidden || (manual && !grid.offsetWidth)) {
            close(false);
            trigger.hidden = true;
            return;
        }
        mount();
    }

    window.CoverDensity = {
        device, account, publish, close, mountGrid,
        get saving() {
            return saving;
        },
        get revision() {
            return revision;
        },
        receive,
        homeButton() {
            return document.getElementById("cover-button").content.firstElementChild.cloneNode(true);
        },
        mountHome(callback) {
            paintHome = callback;
            trigger = home.querySelector(".ph-count");
            mount();
        },
        customize(onChange) {
            custom = editor(onChange);
            custom.cancel.remove();
            custom.apply.remove();
            return custom;
        }
    };
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !document.querySelector("dialog[open]")) close();
    });
    if (library || manual) {
        mountGrid();
        let last;
        let gridFrame = null;
        new ResizeObserver(([entry]) => {
            if (entry.contentRect.width === last) return;
            last = entry.contentRect.width;
            // Reflowing covers can resize the observed container itself.
            // Measure the latest width outside the observer's delivery loop.
            if (gridFrame !== null) return;
            gridFrame = requestAnimationFrame(() => {
                gridFrame = null;
                mountGrid();
            });
        }).observe(library || grid);
    }
})();
