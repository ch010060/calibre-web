/* eslint-env es6 */
(function () {
    "use strict";

    const root = document.getElementById("personal-home");
    const content = root.querySelector("#ph-content");
    const dialog = root.querySelector("dialog");
    const toast = root.querySelector("#ph-toast");
    const {payload: data, words: t} = JSON.parse(document.getElementById("ph-state").textContent);
    const icons = {
        columns: "M3 4h4v16H3zm7 0h4v16h-4zm7 0h4v16h-4z",
        minus: "M5 12h14", plus: "M5 12h14m-7-7v14",
        reading: "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5Q17 3 12 6v14",
        added: "M4 4v16M8 4v16M12 4v16M16 5l5 14",
        recent: "M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v5l3 2",
        suggested: "M10 4Q11 12 19 13Q11 14 10 22Q9 14 1 13Q9 12 10 4ZM19 1v6m-3-3h6",
        favorite: "M12 21S2 14 2 8a5.4 5.4 0 0 1 10-2 5.4 5.4 0 0 1 10 2c0 6-10 13-10 13Z",
        later: "M6 3h12v18l-6-4-6 4z",
        manual: "M3 3h5v15H3zm5 0h5v15H8zm6 1 4-1 3 14-4 1zM2 21h20",
        smart: "M3 4h18l-7 8v6l-4 2v-8z",
        previous: "M15 5l-7 7 7 7", next: "M9 5l7 7-7 7", up: "M5 15l7-7 7 7", down: "M5 9l7 7 7-7",
        close: "M6 6l12 12M6 18L18 6", more: "M4 12h.3M12 12h.3M20 12h.3",
        refresh: "M3 4v6h6M21 20v-6h-6M20 9A8 8 0 0 0 4 9M4 15a8 8 0 0 0 16 0",
        settings: "M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M17 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
        gallery: "M3 4h18v16H3zM3 17l6-6 4 4 3-3 5 5M15 8h.2",
        read: "M7 12l3 3 7-7M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0",
        drag: "M9 6h.2M15 6h.2M9 12h.2M15 12h.2M9 18h.2M15 18h.2"
    };
    const locale = document.documentElement.lang.replace(/_/g, "-") || "en";
    const dayFormat = new Intl.DateTimeFormat(locale, {year: "numeric", month: "short", day: "numeric"});
    const timeFormat = new Intl.DateTimeFormat(locale, {hour: "2-digit", minute: "2-digit", hour12: false});
    const count = (key, n) => t[key].replace("{n}", n);
    const recent = new Date();
    const yesterday = new Date(recent);
    yesterday.setDate(recent.getDate() - 1);
    const dateLabel = (date) => {
        if (!date) return t.unknown;
        if (date.toDateString() === recent.toDateString()) return t.today;
        if (date.toDateString() === yesterday.toDateString()) return t.yesterday;
        return dayFormat.format(date);
    };

    function node(tag, cls, ...children) {
        const el = document.createElement(tag);
        if (cls) el.className = cls;
        el.append(...children);
        return el;
    }

    function icon(key) {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        const path = document.createElementNS(svg.namespaceURI, "path");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("aria-hidden", "true");
        path.setAttribute("d", icons[key]);
        if (key === "more" || key === "drag") path.setAttribute("stroke-width", "3.5");
        svg.append(path);
        return svg;
    }

    function button(label, action, glyph, cls = "") {
        const btn = node("button", cls);
        btn.type = "button";
        if (glyph) btn.append(icon(glyph));
        if (cls.includes("ph-icon") || cls.includes("ph-settings")) {
            btn.title = label;
            btn.setAttribute("aria-label", label);
        }
        if (!cls.includes("ph-icon")) btn.append(node("span", "", label));
        btn.onclick = action;
        return btn;
    }

    function link(url, cls, ...children) {
        const a = node("a", cls, ...children);
        a.href = url;
        return a;
    }

    let toastTimer;
    function notify(text, undo) {
        clearTimeout(toastTimer);
        toast.replaceChildren(text);
        if (undo) toast.append(button(t.undo, undo));
        toast.hidden = false;
        toastTimer = setTimeout(() => {
            toast.hidden = true;
        }, 6500);
    }

    function openPanel(label, cls, ...items) {
        const title = node("h2", "", label);
        title.id = "ph-title";
        dialog.className = cls;
        dialog.replaceChildren(node("div", "ph-heading", title, button(t.close, () => dialog.close(), "close", "ph-icon")), ...items);
        if (!dialog.open) dialog.showModal();
        else dialog.querySelector("button").focus();
        dialog.scrollTop = 0;
    }

    async function post(action, args = {}) {
        const response = await fetch(data.actionUrl, {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf},
            body: JSON.stringify({action, ...args})
        });
        if (!response.ok || response.redirected) throw new Error(t.error);
        return response;
    }

    async function submit(btn, work) {
        if (btn.disabled) return;
        btn.disabled = true;
        try {
            await work();
        } catch (error) {
            if (dialog.open) dialog.close();
            notify(t.error);
        } finally {
            btn.disabled = false;
        }
    }

    // Native lazy loading can fetch an entire 24-book horizontal rail.
    const nearShelf = new IntersectionObserver((entries) => {
        for (const {target, isIntersecting} of entries) {
            if (!isIntersecting || !target.isConnected) continue;
            target.src = target.dataset.cover;
            nearShelf.unobserve(target);
        }
    }, {rootMargin: "350px 0px", scrollMargin: "180px"});

    function cover(book, defer = false) {
        const img = node("img");
        img.alt = "";
        img.loading = "lazy";
        img.decoding = "async";
        if (defer) {
            img.dataset.cover = book.cover;
            nearShelf.observe(img);
        } else {
            img.src = book.cover;
        }
        return img;
    }

    function reader(book, reset) {
        if (!reset) return book.reader;
        const url = new URL(book.reader, location.href);
        url.searchParams.set("p", "1");
        return url.href;
    }

    function resume(book) {
        if (!book.reader) return link(book.gallery, "ph-btn", t.gallery);
        return link(reader(book, book.finished), "ph-btn " + (book.finished ? "" : "ph-resume"),
            icon(book.finished ? "refresh" : "reading"),
            book.finished ? t.reread : book.page > 1 ?
                node("span", "ph-resume-label", node("span", "", count("resume", book.page)),
                    node("span", "ph-short", t.reading)) : t.start);
    }

    function status(book) {
        const page = count("pages", book.total ? book.page + " / " + book.total : book.page);
        const line = node("div", "ph-status");
        if (book.finished) {
            line.append(node("strong", "ph-complete", icon("read"), t.read));
            if (book.total) line.append(count("pages", book.total));
        } else {
            line.append(page);
            if (book.total > 0) {
                const meter = node("progress");
                meter.setAttribute("aria-label", t.progress);
                meter.max = book.total;
                meter.value = book.page;
                line.append(node("b", "", Math.min(Math.round(book.page * 100 / book.total), 99) + "%"), meter);
            }
        }
        return line;
    }

    function tag(book) {
        const type = book.type || "";
        const hue = Array.from(type).reduce((sum, c) => sum + c.codePointAt(0), 0) % 4;
        return node("span", "ph-type ph-t" + hue, type);
    }

    function details(book) {
        return node("div", "ph-meta", [book.author, book.publisher].filter(Boolean).join("　·　"), tag(book));
    }

    function titleLink(book) {
        const a = link(book.gallery, "ph-name", book.title);
        a.title = book.title;
        return a;
    }

    function more(book, kind) {
        return button(t.more + " · " + book.title, () => actions(book, kind), "more", "ph-icon");
    }

    function longPress(a, book, kind) {
        let timer;
        let held = false;
        a.onpointerdown = (event) => {
            held = false;
            if (event.pointerType !== "touch") return;
            const {clientX, clientY} = event;
            a.onpointermove = (move) => {
                if (Math.hypot(move.clientX - clientX, move.clientY - clientY) > 8) clearTimeout(timer);
            };
            timer = setTimeout(() => {
                held = true;
            }, 500);
        };
        a.onpointercancel = () => {
            clearTimeout(timer);
            held = false;
        };
        a.onpointerup = (event) => {
            clearTimeout(timer);
            if (held) {
                event.preventDefault();
                // The touch release outside a newly opened dialog can dismiss it.
                dialog.setAttribute("closedby", "closerequest");
                actions(book, kind);
            }
        };
        a.onclick = (event) => {
            if (held && event.detail) event.preventDefault();
        };
        a.oncontextmenu = (event) => {
            if (event.pointerType === "touch") event.preventDefault();
        };
    }

    function tile(book, kind, feature = false) {
        const reading = kind === "reading";
        const a = link((reading && book.reader) || book.gallery, "ph-cover", cover(book, kind && !feature));
        a.setAttribute("aria-label", (reading && book.reader ? t.reading : t.gallery) + " · " + book.title);
        a.append(icon(reading && book.reader ? "reading" : "gallery"));
        const title = node("div", "ph-title", titleLink(book));
        const caption = node("div", "ph-caption", title);
        const item = node("article", reading || feature ? "ph-reading" : "", a, caption);
        title.append(more(book, kind));
        longPress(a, book, kind);
        if (window.PersonalShelves) {
            item.append(node("div", "ph-quick", window.PersonalShelves.button(book.id, "favorite"),
                window.PersonalShelves.button(book.id, "later")));
        }
        if (reading || feature) {
            if (feature) {
                caption.append(details(book));
            }
            if (book.when) {
                const date = new Date(book.when);
                const stamp = node("small", "", icon("recent"), dateLabel(date) + " " + timeFormat.format(date));
                if (feature) caption.prepend(stamp);
                else caption.append(stamp);
            }
            const controls = node("div", "ph-buttons", resume(book));
            if (feature && book.reader) controls.append(link(book.gallery, "ph-btn", t.gallery));
            if (reading) caption.append(status(book));
            caption.append(controls);
        } else {
            caption.append(node("div", "ph-meta", book.author || "", tag(book)));
            if (kind === "suggested" && book.reason) caption.append(node("small", "ph-reason", icon("suggested"), book.reason));
            if (kind === "recent") caption.append(status(book));
        }
        return item;
    }

    const size = new ResizeObserver((entries) => entries.forEach(({target}) => {
        if (target.isConnected) updateSteps(target);
    }));
    const exposed = new Set();
    const exposures = new IntersectionObserver((entries) => {
        const ids = [];
        for (const {target, isIntersecting, intersectionRatio} of entries) {
            const id = Number(target.dataset.suggestion);
            if (isIntersecting && intersectionRatio >= 0.25 && target.isConnected && !exposed.has(id)) {
                exposures.unobserve(target);
                ids.push(id);
                exposed.add(id);
            }
        }
        if (ids.length) post("expose", {ids}).catch(() => ids.forEach((id) => exposed.delete(id)));
    }, {threshold: 0.25});

    let offset = 0;
    function replaceSuggestions(items) {
        data.shelves.suggested = items;
        const previous = content.querySelector("[data-kind=suggested]");
        if (!previous) return;
        const rail = previous.querySelector(".ph-rail");
        if (rail) size.unobserve(rail);
        exposures.disconnect();
        previous.querySelectorAll("img[data-cover]").forEach((img) => nearShelf.unobserve(img));
        previous.replaceWith(shelf("suggested", previous === content.firstElementChild));
        mountSize();
    }

    function actions(book, kind) {
        const list = node("div", "ph-actions");
        const apply = (key) => button(t[key], (event) => submit(event.currentTarget, async () => {
            const response = await post(key, {id: book.id});
            if (key === "similar") {
                const {books} = await response.json();
                if (!dialog.open || !list.isConnected) return;
                const grid = node("div", "ph-similar");
                books.forEach((item) => grid.append(tile(item, "")));
                if (!books.length) grid.append(t.noMore);
                openPanel(t.similar, "ph-list", grid);
                return;
            }
            dialog.close();
            if (key === "hide" && data.view !== "history") {
                window.PersonalShelves?.refresh();
                await syncShelves();
                notify(t.hidden, (event) => submit(event.currentTarget, async () => {
                    await post("unhide", {id: book.id});
                    location.reload();
                }));
            } else if (key === "dismiss" || key === "reduce") {
                replaceSuggestions(data.shelves.suggested.filter((item) => item.id !== book.id));
                notify(t.updated);
            } else {
                location.reload();
            }
        }));
        if (window.PersonalShelves) {
            list.append(window.PersonalShelves.button(book.id, "favorite", true),
                window.PersonalShelves.button(book.id, "later", true),
                window.PersonalShelves.customSelect(book.id));
        }
        if (book.reader) list.append(resume(book));
        list.append(link(book.gallery, "", icon("gallery"), t.gallery));
        if (book.authorUrl) list.append(link(book.authorUrl, "", t.byAuthor));
        list.append(apply("similar"));
        if (kind === "suggested") {
            if (book.authorUrl) list.append(apply("reduce"));
            list.append(apply("dismiss"));
        } else if (!book.finished) {
            if (book.page > 1) list.append(apply(book.hidden ? "unhide" : "hide"));
            list.append(apply("done"));
            if (book.reader && book.page > 1) list.append(link(reader(book, true), "", t.restart));
        }
        openPanel(book.title, "ph-sheet", list);
    }

    function updateSteps(rail) {
        const section = rail.closest("section");
        if (!section) return;
        const steps = section.querySelector(".ph-steps");
        const end = rail.scrollWidth - rail.clientWidth;
        steps.hidden = end < 2;
        steps.firstChild.disabled = rail.scrollLeft <= 1;
        steps.lastChild.disabled = rail.scrollLeft >= end - 1;
    }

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
    let sizing;
    let columns;
    let preview;
    let customSize;
    let saving = false;
    const preferredWidth = () => data.sizes?.[device];

    function measure() {
        const style = getComputedStyle(content);
        const space = content.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        const standard = Number(style.getPropertyValue("--standard"));
        const legacy = Number(style.getPropertyValue("--columns"));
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

    function sizeControl(initial, onChange) {
        let width = initial;
        const label = node("strong");
        const detail = node("small");
        const range = node("input");
        range.type = "range";
        range.setAttribute("aria-label", t.density);
        const minus = button(t.less, () => select(Number(range.value) - 1), "minus", "ph-icon");
        const plus = button(t.moreBooks, () => select(Number(range.value) + 1), "plus", "ph-icon");
        const restore = button(t.standard, () => change(0));
        const tools = node("div", "ph-size-actions", restore);
        const element = node("div", "ph-sizer", node("div", "ph-measure", label, detail),
            node("div", "ph-range", minus, range, plus), tools);

        function update() {
            const item = choice(width);
            range.min = sizing.min;
            range.max = sizing.max;
            range.value = item.n;
            range.disabled = sizing.min === sizing.max;
            minus.disabled = item.n <= sizing.min;
            plus.disabled = item.n >= sizing.max;
            label.textContent = count("columns", item.n);
            range.setAttribute("aria-valuetext", label.textContent);
            detail.textContent = t[device] + " · " + count("size", item.width);
        }
        function change(value) {
            width = value;
            update();
            onChange(width);
        }
        function select(n) {
            const item = sizing.options[n - sizing.min];
            change(Math.max(112, Math.min(4096, item.width)));
        }
        range.oninput = () => select(Number(range.value));
        update();
        return {element, tools, range, update, change};
    }

    function paintSize() {
        const item = choice(preview ? preview.width : preferredWidth());
        columns = item.n;
        content.style.setProperty("--visible", columns);
        content.style.setProperty("--gap", item.gap + "px");
        content.querySelector(".ph-count span").textContent = count("columns", columns);
        const limit = Math.max(6, columns);
        content.querySelectorAll("[data-suggestion]").forEach((card, i) => {
            card.hidden = i >= limit;
        });
        content.querySelectorAll(".ph-rail").forEach(updateSteps);
    }

    function closeSize() {
        if (!preview || saving) return;
        preview.element.remove();
        preview = null;
        const trigger = content.querySelector(".ph-count");
        trigger.setAttribute("aria-expanded", "false");
        trigger.focus({preventScroll: true});
        paintSize();
    }

    function toggleSize() {
        if (preview) return closeSize();
        const trigger = content.querySelector(".ph-count");
        const width = preferredWidth();
        preview = sizeControl(width, (value) => {
            preview.width = value;
            paintSize();
        });
        preview.width = width;
        const apply = button(t.apply, async () => {
            if (saving || preview.width === width) return closeSize();
            const current = preview;
            saving = true;
            current.element.inert = true;
            try {
                await post("size", {device, width: current.width});
                data.sizes = {...data.sizes, [device]: current.width};
                saving = false;
                closeSize();
            } catch {
                current.element.inert = false;
                saving = false;
                notify(t.error);
            }
        }, null, "ph-btn ph-resume");
        preview.tools.append(button(t.cancel, closeSize), apply);
        trigger.closest(".ph-heading").after(preview.element);
        trigger.setAttribute("aria-expanded", "true");
        preview.range.focus({preventScroll: true});
    }

    function mountSize() {
        const trigger = content.querySelector(".ph-count");
        const heading = trigger.closest(".ph-heading");
        if (preview && heading.nextElementSibling !== preview.element) heading.after(preview.element);
        trigger.setAttribute("aria-expanded", String(!!preview));
        sizing = measure();
        if (preview) preview.update();
        if (customSize?.element.isConnected) customSize.update();
        paintSize();
    }

    function shelf(key, first) {
        const books = data.shelves[key] || [];
        const custom = data.custom?.[key];
        const title = custom?.name || t[key];
        const heading = node(first ? "h1" : "h2", "", icon(custom?.kind || key), title);
        const tools = node("div", "ph-tools");
        const section = node("section", "ph-shelf", node("div", "ph-heading", heading, tools));
        section.dataset.kind = key;
        section.setAttribute("aria-label", title);
        if (custom) tools.append(link(custom.url, "ph-all", t.all, icon("next")));
        if (data.lists[key] && books.length) {
            const label = key === "later" && data.counts.started ?
                count("pending", data.counts.later) + " · " + count("started", data.counts.started) :
                count("books", data.counts[key]);
            heading.append(node("small", "", label));
            if (key !== "reading" || data.counts[key] > books.length) {
                tools.append(link(data.lists[key], "ph-all", t.all, icon("next")));
            }
        }
        if (first) {
            const history = link(data.historyUrl, "ph-history", icon("recent"), node("span", "", t.history));
            history.setAttribute("aria-label", t.history);
            tools.append(history, button("", toggleSize, "columns", "ph-btn ph-count"),
                button(t.settings, settings, "settings", "ph-btn ph-settings"));
        }
        if (key === "added") tools.append(link(data.booksUrl, "ph-all", t.all, icon("next")));
        if (key === "suggested") {
            tools.append(button(t.refresh, (event) => submit(event.currentTarget, async () => {
                // Reuse the visible previews rather than re-running every smart shelf.
                const exclude = new Set(books.slice(0, Math.max(6, columns)).map((b) => b.id));
                for (const key of data.settings.order) {
                    if (data.custom?.[key]) data.shelves[key].forEach((b) => exclude.add(b.id));
                }
                const response = await post("refresh", {offset: offset + 1, exclude: Array.from(exclude).slice(0, 60)});
                const result = await response.json();
                if (section.isConnected && result.books.length) {
                    offset += 1;
                    replaceSuggestions(result.books);
                } else {
                    notify(t.noMore);
                }
            }), "refresh", "ph-refresh"));
        }
        if (!books.length) {
            section.append(node("p", "ph-empty", key === "suggested" ? t.noMore : t.empty));
            return section;
        }
        const countFeatured = (key === "later" || key === "reading") && books.length <= 2 ?
            books.length : Number(key === "reading" && data.settings.focus);
        if (countFeatured) {
            const row = node("div", "ph-feature");
            books.slice(0, countFeatured).forEach((book) => row.append(tile(book, key, true)));
            section.append(row);
            if (countFeatured === books.length) return section;
        }
        const rail = node("div", "ph-rail");
        rail.setAttribute("aria-label", title);
        rail.tabIndex = 0;
        books.slice(countFeatured).forEach((book) => {
            const item = tile(book, key);
            rail.append(item);
            if (key === "suggested") {
                item.dataset.suggestion = book.id;
                exposures.observe(item);
            }
        });
        const step = (name, dir) => button(t[name] + " · " + title, () => {
            const width = rail.firstElementChild.offsetWidth + parseFloat(getComputedStyle(rail).columnGap);
            rail.scrollBy({left: dir * width * Math.max(1, Math.round(rail.clientWidth / width) - 1)});
        }, name, "ph-icon");
        const steps = node("div", "ph-steps", step("previous", -1), step("next", 1));
        steps.hidden = true;
        tools.append(steps);
        section.append(rail);
        rail.onscroll = () => updateSteps(rail);
        size.observe(rail);
        return section;
    }

    function home() {
        size.disconnect();
        nearShelf.disconnect();
        exposures.disconnect();
        const settings = data.settings;
        const active = settings.order.filter((k) => settings.enabled[k] && (data.custom?.[k] || data.shelves[k]?.length));
        content.dataset.density = settings.density;
        content.replaceChildren(...active.map((k, index) => shelf(k, index === 0)));
        if (!active.length) {
            content.append(shelf(settings.order.find((k) => settings.enabled[k]), true),
                link(data.booksUrl, "ph-btn", t.all));
        }
        mountSize();
    }

    // Refill capped rails after a change, including the item after the preview limit.
    let revision = 0;
    async function syncShelves() {
        if (data.view === "history") return;
        const requested = ++revision;
        try {
            const response = await post("shelves");
            const updated = await response.json();
            if (requested !== revision) return;
            const offsets = Array.from(content.querySelectorAll(".ph-rail"),
                (rail) => [rail.closest("section").dataset.kind, rail.scrollLeft]);
            Object.assign(data, updated);
            home();
            offsets.forEach(([key, left]) => {
                const rail = content.querySelector("[data-kind=" + key + "] .ph-rail");
                if (rail) rail.scrollLeft = left;
            });
        } catch {
            if (requested === revision) notify(t.error);
        }
    }

    function settings() {
        if (saving) return;
        closeSize();
        let draft = JSON.parse(JSON.stringify(data.settings));
        const custom = data.custom || {};
        const previous = draft.order.filter((key) => custom[key]);
        const name = (key) => custom[key] ? t[custom[key].kind] + " · " + custom[key].name : t[key];
        const panel = node("div", "ph-panel");
        const hint = node("p", "", t.order);
        hint.setAttribute("role", "status");
        const rows = node("div", "ph-order");
        const picker = node("div", "ph-picker");
        let changeSize;
        const density = sizeControl(preferredWidth(), (width) => {
            changeSize = {device, width};
        });
        customSize = density;
        const focus = node("div", "ph-focus");
        const save = button(t.save, (event) => {
            if (!draft.order.some((key) => draft.enabled[key])) {
                hint.textContent = t.choose;
                panel.scrollTop = 0;
                return;
            }
            submit(event.currentTarget, async () => {
                await post("settings", {settings: draft, previous, size: changeSize});
                location.reload();
            });
        }, null, "ph-btn ph-resume");
        const reset = button(t.reset, () => {
            draft = {
                order: ["reading", "later", "suggested", "added", "favorite", "recent"],
                enabled: {reading: true, added: true, recent: false, suggested: true, favorite: false, later: true},
                focus: false, density: data.settings.density
            };
            density.change(0);
            redraw();
        });
        let dragging;
        function toggle(obj, key) {
            const btn = button(name(key), () => {
                obj[key] = !obj[key];
                btn.setAttribute("aria-checked", String(obj[key]));
                hint.textContent = t.order;
            }, null, "ph-icon ph-toggle");
            btn.setAttribute("role", "switch");
            btn.setAttribute("aria-checked", String(obj[key]));
            return btn;
        }
        function move(key, target) {
            draft.order.splice(draft.order.indexOf(key), 1);
            draft.order.splice(target, 0, key);
            redraw();
            rows.children[target].querySelector("button:not(:disabled)").focus({preventScroll: true});
        }
        function customPicker() {
            const select = node("select");
            select.setAttribute("aria-label", t.addShelf);
            select.append(new Option(t.addShelf, ""));
            for (const kind of ["manual", "smart"]) {
                const group = node("optgroup");
                group.label = t[kind];
                for (const [key, item] of Object.entries(custom)) {
                    if (item.kind === kind && !draft.order.includes(key)) group.append(new Option(item.name, key));
                }
                if (group.childElementCount) select.append(group);
            }
            picker.hidden = select.options.length === 1;
            const add = button(t.add, () => {
                draft.order.push(select.value);
                draft.enabled[select.value] = true;
                redraw();
                rows.lastElementChild.querySelector("[role=switch]").focus();
            }, null, "ph-btn");
            add.disabled = true;
            select.onchange = () => {
                add.disabled = !select.value;
            };
            picker.replaceChildren(select, add);
        }
        function redraw() {
            customPicker();
            rows.replaceChildren();
            draft.order.forEach((key, i) => {
                const row = node("div", "ph-order-row", icon("drag"), icon(custom[key]?.kind || key),
                    node("strong", "", name(key)));
                row.draggable = true;
                row.ondragstart = (e) => {
                    dragging = key;
                    e.dataTransfer.setData("text/plain", key);
                };
                row.ondragover = (e) => {
                    if (dragging) {
                        e.preventDefault();
                        row.classList.add("ph-over");
                    }
                };
                row.ondragleave = () => row.classList.remove("ph-over");
                row.ondragend = () => {
                    dragging = null;
                };
                row.ondrop = (e) => {
                    if (dragging) {
                        e.preventDefault();
                        move(dragging, i);
                        dragging = null;
                    }
                };
                for (const [label, direction] of [["up", -1], ["down", 1]]) {
                    const btn = button(t[label] + " · " + name(key), () => move(key, i + direction), label, "ph-icon");
                    btn.disabled = !draft.order[i + direction];
                    row.append(btn);
                }
                row.append(toggle(draft.enabled, key));
                rows.append(row);
            });
            focus.replaceChildren(node("div", "", node("h3", "", t.focus), node("p", "", t.focusTip)), toggle(draft, "focus"));
            hint.textContent = t.order;
        }
        panel.append(node("h3", "", t.shelves), hint, picker, rows, node("h3", "", t.density),
            node("p", "", t.sizeTip), density.element, focus, node("p", "", t.tip));
        redraw();
        openPanel(t.settings, "ph-custom", panel, node("div", "ph-footer", reset,
            button(t.cancel, () => dialog.close(), null, "ph-btn"), save));
    }

    function historyRow(book, date) {
        const coverLink = link(book.gallery, "ph-thumb", cover(book));
        coverLink.setAttribute("aria-label", t.gallery + " · " + book.title);
        return node("article", "ph-entry",
            node("time", "", date ? timeFormat.format(date) : "—"), coverLink,
            node("div", "ph-info", titleLink(book), details(book)),
            status(book), resume(book), more(book, "history"));
    }

    function menu(label, options) {
        const select = node("select", "", node("option", "", label));
        select.firstChild.value = "";
        select.setAttribute("aria-label", label);
        for (const [value, text] of options) {
            const option = node("option", "", text);
            option.value = value;
            select.append(option);
        }
        return select;
    }

    function showHistory() {
        const counter = node("small");
        const heading = node("div", "ph-top", link(data.homeUrl, "", icon("previous"), t.home),
            node("h1", "", t.history), counter);
        const items = data.history.map((b) => ({
            book: b, date: b.when ? new Date(b.when) : null,
            search: [b.title, b.author, b.publisher].join(" ").normalize("NFKC").toLowerCase()
        }));
        const search = node("input");
        search.type = "search";
        search.placeholder = t.search;
        search.setAttribute("aria-label", t.search);
        const state = menu(t.state, [["reading", t.progress], ["done", t.read]]);
        const types = new Set(data.history.map((b) => b.type).filter(Boolean));
        const type = menu(t.type, Array.from(types).sort().map((v) => [v, v]));
        const range = menu(t.date, [[1, t.today], [7, t.week], [30, t.month]]);
        const clear = button(t.clear, () => {
            search.value = state.value = type.value = range.value = "";
            update();
        });
        const filters = node("div", "ph-filters", search, state, type, range, clear);
        const timeline = node("div", "ph-timeline");
        let selected;
        let limit;
        function render() {
            timeline.replaceChildren();
            counter.textContent = count("count", selected.length);
            if (!selected.length) timeline.append(node("p", "ph-empty", t.none));
            let day;
            selected.slice(0, limit).forEach(({book, date}) => {
                const label = dateLabel(date);
                if (day !== label) {
                    const calendar = date && (label === t.today || label === t.yesterday) ? dayFormat.format(date) : "";
                    timeline.append(node("h2", "", label, node("small", "", calendar)));
                    day = label;
                }
                timeline.append(historyRow(book, date));
            });
            if (selected.length > limit) {
                timeline.append(button(t.load, () => {
                    limit += 80;
                    render();
                }, null, "ph-btn"));
            }
        }
        function update() {
            const terms = search.value.normalize("NFKC").toLowerCase().trim().split(/\s+/);
            const start = new Date();
            start.setHours(0, 0, 0, 0);
            start.setDate(start.getDate() - Number(range.value) + 1);
            selected = items.filter(({book, date, search: haystack}) =>
                (!type.value || type.value === book.type) &&
                (!range.value || (date && date >= start)) &&
                (!state.value || (book.finished ? "done" : "reading") === state.value) &&
                terms.every((term) => haystack.includes(term)));
            limit = 80;
            render();
        }
        filters.oninput = update;
        content.append(heading, filters, timeline);
        update();
    }

    root.addEventListener("pointerdown", () => dialog.setAttribute("closedby", "any"), true);
    document.addEventListener("personal-shelves-changed", () => {
        if (dialog.open && dialog.classList.contains("ph-sheet")) dialog.close();
        syncShelves();
    });
    if (data.view === "history") {
        showHistory();
    } else {
        home();
        let lastWidth;
        new ResizeObserver(([entry]) => {
            if (entry.contentRect.width === lastWidth) return;
            lastWidth = entry.contentRect.width;
            mountSize();
        }).observe(content);
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && !dialog.open) closeSize();
        });
    }
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) syncShelves();
    });
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) location.reload();
    });
})();
