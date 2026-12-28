/* eslint-env es6 */
(function () {
    "use strict";

    const root = document.getElementById("personal-home");
    const densityControl = window.CoverDensity;
    const content = root.querySelector("#ph-content");
    const pane = root.closest(".col-sm-10") || document.scrollingElement;
    const dialog = root.querySelector("dialog");
    const toast = root.querySelector("#ph-toast");
    const {payload: data, words: t} = JSON.parse(document.getElementById("ph-state").textContent);
    const icons = {
        reading: "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5Q17 3 12 6v14",
        added: "M4 4v16M8 4v16M12 4v16M16 5l5 14",
        recent: "M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v5l3 2",
        suggested: "M10 4Q11 12 19 13Q11 14 10 22Q9 14 1 13Q9 12 10 4ZM19 1v6m-3-3h6",
        favorite: "M12 21S2 14 2 8a5.4 5.4 0 0 1 10-2 5.4 5.4 0 0 1 10 2c0 6-10 13-10 13Z",
        later: "M6 3h12v18l-6-4-6 4z",
        arrivals: "M4 17q2-3 2-8a6 6 0 0 1 12 0q0 5 2 8zM10 20q2 3 4 0",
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
    let today = new Date().toDateString();
    const dateLabel = (date) => {
        if (!date) return t.unknown;
        if (date.toDateString() === today) return t.today;
        const yesterday = new Date();
        yesterday.setDate(yesterday.getDate() - 1);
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
            body: JSON.stringify({action, ...args, account: data.account})
        });
        if (response.redirected || [401, 403].includes(response.status) ||
            (["shelves", "history"].includes(action) && [400, 409].includes(response.status))) {
            // A restored tab may belong to a previous login or have an expired CSRF token.
            root.hidden = true;
            location.reload();
        }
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

    // The server sizes thumbnails by height. The contain box bounds even very
    // narrow artwork without opening each original to learn its aspect ratio.
    const coverHeights = new Map();
    function sizeCover(img, height) {
        const key = img.dataset.cover;
        const pixels = height * window.devicePixelRatio;
        if (pixels > (coverHeights.get(key) || 0)) coverHeights.set(key, pixels);
    }

    function loadCover(img, priority) {
        const key = img.dataset.cover;
        // Leave 25% sampling headroom for fine lettering at fractional zoom.
        const pixels = coverHeights.get(key) * 1.25;
        const tier = pixels <= 225 ? "sm" : pixels <= 450 ? "md" : "lg";
        const src = key.replace(/\/lg(?=\?|$)/, "/" + tier);
        const loading = priority === "low" ? "lazy" : "eager";
        if (img.fetchPriority !== priority) img.fetchPriority = priority;
        if (img.loading !== loading) img.loading = loading;
        if (img.getAttribute("src") !== src) img.src = src;
    }

    const directions = new WeakMap();
    function forward(element, position) {
        const last = directions.get(element);
        if (last?.position === position) return last.forward;
        const ahead = !last || position > last.position;
        directions.set(element, {position, forward: ahead});
        return ahead;
    }

    // Plan across all shelves after positioning. A native lazy image alone may
    // fetch an entire 24-book rail, including the wrong end on a return visit.
    let returning, coverFrame, nearby, layoutWidth;
    function scheduleCovers(event) {
        if (event?.type === "scroll") {
            const row = event.target;
            if (row.classList?.contains("ph-rail")) forward(row, row.scrollLeft);
            else forward(pane, pane.scrollTop);
        }
        clearTimeout(nearby);
        if (coverFrame) return;
        coverFrame = requestAnimationFrame(() => {
            coverFrame = null;
            // Wait for paintSize to replace the previous column count after a resize.
            if (root.style.visibility === "hidden" || returning || layoutWidth !== content.clientWidth) return;
            const viewport = pane.getBoundingClientRect();
            const top = Math.max(0, viewport.top);
            const bottom = Math.min(window.innerHeight, viewport.bottom);
            const down = forward(pane, pane.scrollTop);
            const nearTop = down ? top : top - 350;
            const nearBottom = down ? bottom + 350 : bottom;
            const full = [], partial = [], next = [];
            for (const row of content.querySelectorAll(".ph-rail, .ph-feature")) {
                const box = row.getBoundingClientRect();
                if (box.bottom <= nearTop || box.top >= nearBottom) continue;
                const right = forward(row, row.scrollLeft);
                const start = Math.max(0, viewport.left, box.left);
                const end = Math.min(window.innerWidth, viewport.right, box.right);
                const nearStart = right ? start : start - box.width;
                const nearEnd = right ? end + box.width : end;
                for (const img of row.querySelectorAll("img[data-cover]")) {
                    const rect = img.getBoundingClientRect();
                    if (!rect.width || !rect.height || rect.right <= nearStart || rect.left >= nearEnd ||
                        rect.bottom <= nearTop || rect.top >= nearBottom) continue;
                    const x = rect.right > start && rect.left < end;
                    const y = rect.bottom > top && rect.top < bottom;
                    if (x && y) {
                        sizeCover(img, rect.height);
                        const inside = rect.left >= start && rect.right <= end &&
                            rect.top >= top && rect.bottom <= bottom;
                        (inside ? full : partial).push(img);
                    } else if ((x || y) && !img.hasAttribute("src")) {
                        next.push([img, rect.height]);
                    }
                }
            }
            for (const img of full.concat(partial)) loadCover(img, img.fetchPriority === "high" ? "high" : "auto");
            // Let scroll reversals replace the speculative batch before it starts.
            if (!next.length) return;
            nearby = setTimeout(() => {
                if (document.hidden || root.style.visibility === "hidden" || returning) return;
                for (const [img, height] of next) {
                    if (img.isConnected) sizeCover(img, height);
                }
                for (const [img] of next) {
                    if (img.isConnected) loadCover(img, "low");
                }
            }, 80);
        });
    }

    function cover(book, defer = false, leading = false) {
        const img = node("img");
        img.alt = "";
        img.loading = leading ? "eager" : "lazy";
        if (leading) img.fetchPriority = "high";
        img.decoding = "async";
        if (defer) img.dataset.cover = book.cover;
        else img.src = book.cover;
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

    function labelCover(anchor, book, action) {
        let label = action + " · " + book.title;
        if (book.language === "zh" || book.language === "ja") {
            const name = book.language === "zh" ? "中文" : "日文";
            const flag = node("span", "book-language-flag", name);
            flag.dataset.language = book.language;
            anchor.append(flag);
            label += " · " + name;
        }
        anchor.setAttribute("aria-label", label);
    }

    function tile(book, kind, feature = false, leading = false, previous) {
        const reading = kind === "reading";
        const image = previous?.querySelector(".ph-cover img");
        const kept = image?.dataset.cover === book.cover;
        if (kept) image.fetchPriority = leading ? "high" : "auto";
        const a = link((reading && book.reader) || book.gallery, "ph-cover",
            kept ? image : cover(book, kind, leading));
        labelCover(a, book, reading && book.reader ? t.reading : t.gallery);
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
            caption.append(node("div", "ph-meta", book.author || book.publisher || "", tag(book)));
            if (kind === "suggested" && book.reason) caption.append(node("small", "ph-reason", icon("suggested"), book.reason));
            if (kind === "recent") caption.append(status(book));
        }
        return item;
    }

    const size = new ResizeObserver((entries) => entries.forEach(({target}) => {
        if (target.isConnected) updateSteps(target);
    }));
    const exposed = new Set();
    // The rail can scroll past the first row. Only rotate what this tab actually saw.
    const seen = new Set();
    let previousBatches = [];
    const exposures = new IntersectionObserver((entries) => {
        if (document.hidden) return;
        const ids = [];
        for (const {target, isIntersecting, intersectionRatio} of entries) {
            const id = Number(target.dataset.suggestion);
            if (isIntersecting && intersectionRatio >= 0.25 && target.isConnected && !target.hidden) {
                exposures.unobserve(target);
                seen.add(id);
                if (exposed.has(id)) continue;
                ids.push(id);
                exposed.add(id);
            }
        }
        if (ids.length) post("expose", {ids}).catch(() => ids.forEach((id) => exposed.delete(id)));
    }, {threshold: 0.25});

    let revision = 0;
    let offset = 0;
    let keepThrough = 0;
    function seenSuggestions() {
        return (data.shelves.suggested || []).filter((book) => seen.has(book.id)).map((book) => book.id);
    }

    function rememberDepartures(items) {
        // Metadata-only updates and reordering must not consume a rotation slot.
        const retained = new Set(items.map((book) => book.id));
        const departed = seenSuggestions().filter((id) => !retained.has(id));
        if (departed.length) previousBatches = [departed, ...previousBatches].slice(0, 2);
        for (const id of seen) {
            if (!retained.has(id)) seen.delete(id);
        }
    }

    function replaceSuggestions(items) {
        revision++;
        keepThrough = 0;
        data.shelves.suggested = items;
        home();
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

    let columns;

    function paintSize(item, error) {
        if (error) return notify(error);
        layoutWidth = content.clientWidth;
        columns = item.n;
        content.style.setProperty("--visible", columns);
        content.style.setProperty("--gap", item.gap + "px");
        const limit = Math.max(6, columns, keepThrough);
        content.querySelectorAll("[data-suggestion]").forEach((card, i) => {
            card.hidden = i >= limit;
        });
        content.querySelectorAll(".ph-rail").forEach(updateSteps);
        scheduleCovers();
    }

    const rendered = new WeakMap();
    function shelf(key, first, previous) {
        const books = data.shelves[key] || [];
        const custom = data.custom?.[key];
        const signature = JSON.stringify([books, custom, first, data.counts[key],
            key === "later" && data.counts.started, key === "reading" && data.settings.focus, today]);
        if (previous && signature === rendered.get(previous)) return previous;
        const cards = new Map(Array.from(previous?.querySelectorAll("article") || [],
            (card) => [card.dataset.book, card]));
        function cardFor(book, feature, leading) {
            const id = String(book.id);
            const prior = cards.get(id);
            const version = JSON.stringify([book, feature, leading, today]);
            if (prior && rendered.get(prior) === version) return prior;
            const card = tile(book, key, feature, leading, prior);
            card.dataset.book = id;
            rendered.set(card, version);
            return card;
        }
        const title = custom?.name || t[key];
        const heading = node(first ? "h1" : "h2", "", icon(custom?.kind || key), title);
        const tools = node("div", "ph-tools");
        const section = node("section", "ph-shelf", node("div", "ph-heading", heading, tools));
        rendered.set(section, signature);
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
            tools.append(history, densityControl.homeButton(),
                button(t.settings, settings, "settings", "ph-btn ph-settings"));
        }
        if (key === "added") tools.append(link(data.booksUrl, "ph-all", t.all, icon("next")));
        if (key === "suggested") {
            tools.append(button(t.refresh, (event) => submit(event.currentTarget, async () => {
                const batches = [seenSuggestions(), ...previousBatches];
                // Custom shelf exclusions must survive even when older batches are relaxed.
                const exclude = new Set();
                for (const key of data.settings.order) {
                    if (data.custom?.[key]) data.shelves[key].forEach((b) => exclude.add(b.id));
                }
                const response = await post("refresh", {offset: offset + 1, batches, exclude: Array.from(exclude).slice(0, 60)});
                const result = await response.json();
                if (section.isConnected && result.books.length) {
                    rememberDepartures(result.books);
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
            books.slice(0, countFeatured).forEach((book, i) => row.append(cardFor(book, true, first && i === 0)));
            section.append(row);
            if (countFeatured === books.length) return section;
        }
        const rail = node("div", "ph-rail");
        rail.setAttribute("aria-label", title);
        rail.tabIndex = 0;
        books.slice(countFeatured).forEach((book, i) => {
            const item = cardFor(book, false, first && !countFeatured && i === 0);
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
        const settings = data.settings;
        const active = settings.order.filter((k) => settings.enabled[k] && (data.custom?.[k] || data.shelves[k]?.length));
        if (data.shelves.arrivals?.length && root.dataset.arrivals) {
            data.lists.arrivals = root.dataset.arrivals;
            const after = active.includes("later") ? "later" : "reading";
            active.splice(active.indexOf(after) + 1, 0, "arrivals");
        }
        const sections = new Map(Array.from(content.children, (el) => [el.dataset.kind || "", el]));
        const offsets = new Map();
        const keys = active.length ? active : [settings.order.find((k) => settings.enabled[k])];
        const next = keys.map((key, i) => {
            const current = sections.get(key);
            const left = current?.querySelector(".ph-rail")?.scrollLeft;
            const updated = shelf(key, i === 0, current);
            if (updated !== current && left) offsets.set(updated, left);
            return updated;
        });
        if (!active.length) next.push(sections.get("") || link(data.booksUrl, "ph-btn", t.all));
        if (next.length === content.children.length && next.every((item, i) => item === content.children[i])) return;
        for (const previous of sections.values()) {
            if (next.includes(previous)) continue;
            const rail = previous.querySelector(".ph-rail");
            if (rail) size.unobserve(rail);
            previous.querySelectorAll("[data-suggestion]").forEach((card) => exposures.unobserve(card));
            previous.remove();
        }
        next.forEach((section, i) => {
            if (content.children[i] !== section) content.insertBefore(section, content.children[i] || null);
        });
        densityControl.mountHome(paintSize);
        for (const [section, left] of offsets) {
            const rail = section.querySelector(".ph-rail");
            if (rail) rail.scrollTo({left, behavior: "instant"});
        }
    }

    // Keep only book IDs and geometry in this history entry. Cards always come from the current account.
    function rememberBook(event) {
        const link = event.target.closest("a[href]:not([target], [download])");
        if (!link || event.defaultPrevented || event.button || event.ctrlKey || event.shiftKey ||
            event.altKey || event.metaKey || link.origin !== location.origin) return;
        const card = link.closest("article[data-book]") ||
            Array.from(content.querySelectorAll(".ph-cover")).find((a) => a.href === link.href)?.closest("article");
        const position = {
            account: data.account, until: Date.now() + (30 * 60000),
            retain: (data.shelves.suggested || []).map((book) => book.id), offset, batches: previousBatches,
            top: pane.scrollTop,
            rails: Array.from(content.querySelectorAll(".ph-rail")).filter((rail) => rail.scrollLeft)
                .map((rail) => [rail.closest("section").dataset.kind, rail.scrollLeft])
        };
        if (card) {
            const box = card.getBoundingClientRect();
            const shelf = card.closest("section");
            const rail = card.closest(".ph-rail");
            Object.assign(position, {
                kind: shelf.dataset.kind, book: card.dataset.book,
                index: Array.from(shelf.querySelectorAll("article")).indexOf(card),
                x: box.left - (rail?.getBoundingClientRect().left || 0),
                height: pane.clientHeight,
                y: box.top - pane.getBoundingClientRect().top
            });
        }
        history.replaceState({...history.state, homePosition: position}, "");
    }

    function savedPosition() {
        const saved = history.state?.homePosition;
        return saved?.account === data.account && saved.until > Date.now() ? saved : null;
    }

    function alignBook(saved) {
        pane.scrollTop = saved.top;
        const sections = new Map(Array.from(content.children, (el) => [el.dataset.kind, el]));
        for (const [kind, left] of saved.rails) {
            sections.get(kind)?.querySelector(".ph-rail")?.scrollTo({left, behavior: "instant"});
        }
        const section = sections.get(saved.kind);
        if (!section) return;
        // When access was revoked, the nearest surviving card takes its place.
        const cards = Array.from(section.querySelectorAll("article[data-book]:not([hidden])"));
        const card = cards.find((item) => item.dataset.book === saved.book) ||
            cards[Math.min(saved.index, cards.length - 1)];
        if (!card) return;
        const rail = card.closest(".ph-rail");
        const box = card.getBoundingClientRect();
        if (rail) {
            const x = Math.max(0, Math.min(saved.x, rail.clientWidth - box.width));
            rail.scrollBy({left: box.left - rail.getBoundingClientRect().left - x, behavior: "instant"});
        }
        const y = saved.height === pane.clientHeight ? saved.y :
            Math.max(0, Math.min(saved.y, pane.clientHeight - box.height));
        pane.scrollBy({top: box.top - pane.getBoundingClientRect().top - y, behavior: "instant"});
        const img = card.querySelector(".ph-cover img");
        // The same book can also be displayed as a larger feature on another rail.
        for (const copy of content.querySelectorAll("img[data-cover]")) {
            if (copy.dataset.cover === img.dataset.cover) sizeCover(copy, copy.getBoundingClientRect().height);
        }
        loadCover(img, "high");
    }

    // Refill capped rails after a change, including the item after the preview limit.
    let updateHistory;
    function displayHome() {
        if (returning?.kind === "suggested" && data.shelves.suggested) {
            keepThrough = Math.min(returning.index + 1, data.shelves.suggested.length);
        }
        home();
        if (returning) {
            const saved = returning;
            returning = null;
            alignBook(saved);
            // Preserve scrolling during a slow load across the navigation bar's pageshow reset.
            if (document.readyState !== "complete") {
                let top;
                window.addEventListener("pageshow", () => {
                    top = pane.scrollTop;
                }, {capture: true, once: true});
                window.addEventListener("pageshow", () => {
                    pane.scrollTop = top;
                }, {once: true});
            }
        }
        root.style.visibility = "";
        scheduleCovers();
    }

    async function syncShelves() {
        const requested = ++revision;
        const sizeRevision = densityControl?.revision;
        try {
            const rotation = offset || previousBatches.length ? {offset, batches: previousBatches} : {};
            const retain = returning?.retain || data.shelves.suggested?.map((book) => book.id);
            if (retain?.length) rotation.retain = retain;
            const response = await post(updateHistory ? "history" : "shelves", rotation);
            const updated = await response.json();
            if (requested !== revision) return;
            const day = new Date().toDateString();
            if (updateHistory) {
                if (day !== today || JSON.stringify(updated.history) !== JSON.stringify(data.history)) {
                    today = day;
                    data.history = updated.history;
                    updateHistory();
                }
                return;
            }
            today = day;
            if (sizeRevision === densityControl.revision) densityControl.receive(updated.sizes?.[densityControl.device]);
            for (const book of updated.shelves.suggested || []) {
                const previous = data.shelves.suggested?.find((item) => item.id === book.id);
                if (previous) book.reason = previous.reason;
            }
            rememberDepartures(updated.shelves.suggested || []);
            Object.assign(data, updated);
            displayHome();
        } catch {
            if (requested !== revision) return;
            if (root.style.visibility === "hidden") return location.reload();
            if (returning && !root.hidden) home();
            returning = null;
            notify(t.error);
        }
    }

    function settings() {
        if (densityControl.saving) return;
        densityControl.close(false);
        const original = JSON.stringify(data.settings);
        let draft = JSON.parse(original);
        const custom = data.custom || {};
        const previous = draft.order.filter((key) => custom[key]);
        const name = (key) => custom[key] ? t[custom[key].kind] + " · " + custom[key].name : t[key];
        const panel = node("div", "ph-panel");
        const hint = node("p", "", t.order);
        hint.setAttribute("role", "status");
        const rows = node("div", "ph-order");
        const picker = node("div", "ph-picker");
        let changeSize;
        const density = densityControl.customize((width) => {
            changeSize = {device: densityControl.device, width};
        });
        const focus = node("div", "ph-focus");
        const save = button(t.save, (event) => {
            if (!draft.order.some((key) => draft.enabled[key])) {
                hint.textContent = t.choose;
                panel.scrollTop = 0;
                return;
            }
            submit(event.currentTarget, async () => {
                if (JSON.stringify(draft) !== original) {
                    await post("settings", {settings: draft, previous, size: changeSize});
                } else if (changeSize) {
                    await post("size", changeSize);
                }
                if (changeSize) densityControl.publish(changeSize.width);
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
            density.element, focus, node("p", "", t.tip));
        redraw();
        openPanel(t.settings, "ph-custom", panel, node("div", "ph-footer", reset,
            button(t.cancel, () => dialog.close(), null, "ph-btn"), save));
    }

    function historyRow(book, date, leading) {
        const coverLink = link(book.gallery, "ph-thumb", cover(book, false, leading));
        labelCover(coverLink, book, t.gallery);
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
        let items;
        const search = node("input");
        search.type = "search";
        search.placeholder = t.search;
        search.setAttribute("aria-label", t.search);
        const state = menu(t.state, [["reading", t.progress], ["done", t.read]]);
        const type = menu(t.type, []);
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
            selected.slice(0, limit).forEach(({book, date}, i) => {
                const label = dateLabel(date);
                if (day !== label) {
                    const calendar = date && (label === t.today || label === t.yesterday) ? dayFormat.format(date) : "";
                    timeline.append(node("h2", "", label, node("small", "", calendar)));
                    day = label;
                }
                timeline.append(historyRow(book, date, i === 0));
            });
            if (selected.length > limit) {
                timeline.append(button(t.load, () => {
                    limit += 80;
                    render();
                }, null, "ph-btn"));
            }
        }
        function update(keepLimit = false) {
            const terms = search.value.normalize("NFKC").toLowerCase().trim().split(/\s+/);
            const start = new Date();
            start.setHours(0, 0, 0, 0);
            start.setDate(start.getDate() - Number(range.value) + 1);
            selected = items.filter(({book, date, search: haystack}) =>
                (!type.value || type.value === book.type) &&
                (!range.value || (date && date >= start)) &&
                (!state.value || (book.finished ? "done" : "reading") === state.value) &&
                terms.every((term) => haystack.includes(term)));
            if (!keepLimit || !limit) limit = 80;
            render();
        }
        filters.oninput = () => update();
        content.append(heading, filters, timeline);
        updateHistory = () => {
            items = data.history.map((b) => ({
                book: b, date: b.when ? new Date(b.when) : null,
                search: [b.title, b.author, b.publisher].join(" ").normalize("NFKC").toLowerCase()
            }));
            const current = type.value;
            const types = new Set(data.history.map((b) => b.type).filter(Boolean));
            if (current) types.add(current);
            type.replaceChildren(type.firstChild, ...Array.from(types).sort().map((v) => new Option(v, v)));
            type.value = current;
            update(true);
        };
        updateHistory();
    }

    root.addEventListener("pointerdown", () => dialog.setAttribute("closedby", "any"), true);
    document.addEventListener("personal-shelves-changed", () => {
        if (dialog.open && dialog.classList.contains("ph-sheet")) dialog.close();
        syncShelves();
    });
    if (data.view === "history") {
        showHistory();
    } else {
        root.addEventListener("click", rememberBook);
        pane.addEventListener("scroll", scheduleCovers, true);
        window.addEventListener("scroll", scheduleCovers);
        window.addEventListener("resize", scheduleCovers);
        function watchDensity() {
            window.matchMedia("(resolution: " + window.devicePixelRatio + "dppx)").addEventListener("change", () => {
                watchDensity();
                scheduleCovers();
            }, {once: true});
        }
        watchDensity();
        if (performance.getEntriesByType("navigation")[0]?.type === "back_forward") returning = savedPosition();
        if (returning) {
            offset = returning.offset;
            previousBatches = returning.batches;
            const current = new Map(data.shelves.suggested?.map((book) => [book.id, book]));
            if (returning.retain.length && returning.retain.every((id) => current.has(id))) {
                data.shelves.suggested = returning.retain.map((id) => current.get(id));
                displayHome();
            } else if (!returning.retain.length || !data.settings.enabled.suggested) {
                displayHome();
            } else {
                syncShelves();
            }
        } else {
            home();
        }
        window.addEventListener("pagehide", (event) => {
            if (event.persisted) {
                revision++;
                root.style.visibility = "hidden";
            }
        });
        let lastWidth;
        let resizeFrame = null;
        new ResizeObserver(([entry]) => {
            if (entry.contentRect.width === lastWidth) return;
            lastWidth = entry.contentRect.width;
            // Changing the column count resizes this same container. Measure
            // the latest width once the observer has finished delivering.
            if (resizeFrame !== null) return;
            resizeFrame = requestAnimationFrame(() => {
                resizeFrame = null;
                if (content.isConnected && content.clientWidth) densityControl.mountHome(paintSize);
            });
        }).observe(content);
    }
    // A BFCache return can fire both events before the first visible frame.
    let scheduled;
    function scheduleSync() {
        if (document.hidden || scheduled) return;
        scheduled = requestAnimationFrame(() => {
            scheduled = null;
            if (!document.hidden) syncShelves();
        });
    }
    document.addEventListener("visibilitychange", () => {
        exposures.disconnect();
        if (document.hidden) return;
        content.querySelectorAll("[data-suggestion]").forEach((card) => exposures.observe(card));
        scheduleSync();
    });
    function restoreHome() {
        if (!updateHistory) returning = savedPosition();
        scheduleSync();
    }
    window.addEventListener("calibre-comic-return", restoreHome);
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) restoreHome();
    });
})();
