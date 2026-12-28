/* global getPath */
(function () {
    "use strict";
    const input = document.querySelector("#query");
    const panel = document.querySelector("#search-suggest");
    if (!input || !panel) return;

    const form = input.form;
    const historyURL = form.dataset.history;
    const status = document.querySelector("#search-status");
    const tw = /^zh[-_](Hant[-_])?TW$/i.test(document.documentElement.lang);
    const tr = (zh, en) => tw ? zh : en;
    const recent = tr("最近搜尋", "Recent searches");
    const settings = tr("搜尋偏好", "Search preferences");
    const clearText = tr("清除全部", "Clear all");
    const unavailable = tr("暫時無法載入搜尋紀錄，仍可直接搜尋。", "History is unavailable. You can still search.");
    let request, debounce, preview, enterTimer, leaveTimer, confirmation;
    let current = -1;
    let composing = false;
    let returningFocus = false;
    let expanded = false;
    let saving;
    let items = [];

    function element(tag, cls, text) {
        const el = document.createElement(tag);
        el.className = cls;
        if (text) el.textContent = text;
        return el;
    }

    function button(cls, label, action) {
        const el = element("button", cls, label);
        el.type = "button";
        el.addEventListener("click", action);
        return el;
    }

    function iconButton(cls, icon, label, action) {
        const el = button(cls, "", action);
        el.title = label;
        el.setAttribute("aria-label", label);
        const symbol = element("span", "glyphicon glyphicon-" + icon);
        symbol.setAttribute("aria-hidden", "true");
        el.append(symbol);
        return el;
    }

    function closePreview(cancelHover = true) {
        if (cancelHover) clearTimeout(enterTimer);
        clearTimeout(leaveTimer);
        if (preview) {
            preview.controller.abort();
            preview.toggle.setAttribute("aria-expanded", "false");
            if (preview.card.contains(document.activeElement)) preview.toggle.focus({ preventScroll: true });
            preview.card.remove();
            preview = null;
        }
    }

    // Cancel at the time of the interaction, not after the debounce interval.
    function dismiss() {
        clearTimeout(debounce);
        clearTimeout(confirmation);
        request?.abort();
        closePreview();
        panel.hidden = true;
        panel.replaceChildren();
        items = [];
        current = -1;
        status.textContent = "";
    }

    function fitPanel() {
        if (panel.hidden) return;
        const rect = input.getBoundingClientRect();
        const viewport = window.visualViewport;
        const minimum = panel.querySelector(".sh-advanced") ? 440 : 330;
        const available = Math.min(document.documentElement.clientWidth, viewport?.width || Infinity) - 16;
        const start = (viewport?.offsetLeft || 0) + 8;
        const width = getComputedStyle(panel).position === "fixed" ? available :
            Math.min(Math.max(minimum, rect.width), available);
        const left = Math.max(start, Math.min(rect.left, start + available - width));
        const bottom = viewport ? viewport.height + viewport.offsetTop : window.innerHeight;
        panel.style.setProperty("--sh-width", width + "px");
        const origin = panel.offsetParent?.getBoundingClientRect().left || 0;
        panel.style.setProperty("--sh-left", left - origin + "px");
        panel.style.setProperty("--sh-height", Math.max(120, bottom - panel.getBoundingClientRect().top - 12) + "px");
    }

    function show(children, announcement) {
        panel.replaceChildren(...children);
        panel.hidden = false;
        fitPanel();
        status.textContent = announcement;
        items = Array.from(panel.querySelectorAll(".suggest-item, .sh-replay"));
        current = -1;
    }

    function submit(term, mode) {
        if (!term) {
            input.focus();
            return;
        }
        input.value = term;
        dismiss();
        // Replay only this request in its original mode, even on back navigation.
        const flag = form.elements.namedItem("ai");
        const previous = flag.value;
        if (mode) flag.value = mode === "ai" ? "1" : "0";
        try {
            form.submit();
        } finally {
            flag.value = previous;
        }
    }

    function replaySearch(item) {
        if (item.mode !== "advanced") {
            submit(item.query, item.mode);
            return;
        }
        // Only send the account-local ID. The summary is never a keyword query.
        dismiss();
        const replay = document.createElement("form");
        replay.method = "post";
        replay.action = form.dataset.advanced;
        const id = document.createElement("input");
        id.type = "hidden";
        id.name = "history_id";
        id.value = item.id;
        replay.append(form.elements.csrf_token.cloneNode(true), id);
        document.body.append(replay);
        replay.submit();
        replay.remove();
    }

    function bookLink(book, cls) {
        const link = element("a", cls);
        link.href = book.href;
        const img = document.createElement("img");
        img.alt = "";
        img.src = book.cover;
        const text = element("span", "meta");
        text.append(element("span", "title", book.title),
            element("span", "author", (book.authors || []).join(", ")));
        link.append(img, text);
        return link;
    }

    function creatorLink(item) {
        const link = element("a", "suggest-item sh-creator");
        link.href = item.href;
        const portrait = element("span", "sh-portrait", Array.from(item.name)[0]);
        portrait.setAttribute("aria-hidden", "true");
        if (item.portrait) {
            const img = document.createElement("img");
            img.alt = "";
            img.addEventListener("error", () => img.remove());
            img.src = item.portrait;
            portrait.append(img);
        }
        const kind = item.kind === "社團" ? tr("社團", "Circle") : tr("作者", "Author");
        link.append(portrait, element("span", "sh-term", item.name),
            element("span", "sh-kind", kind + " · " + item.count),
            element("span", "glyphicon glyphicon-menu-right"));
        return link;
    }

    function showSuggestions(term, data) {
        const books = data.suggestions || [];
        const { creators = [], tags = [], series = [] } = data.groups || {};
        const list = element("div", "sh-scroll sh-categories");
        function group(title, cls, rows) {
            if (!rows.length) return;
            const section = element("div", cls);
            section.append(...rows);
            list.append(element("div", "sh-heading", title), section);
        }
        function choice(item) {
            const el = button("suggest-item sh-filter", "", () => submit(item.query, "keyword"));
            el.append(element("span", "sh-term", item.name), element("span", "sh-kind", String(item.count)));
            return el;
        }
        group(tr("作者與社團", "Authors and circles"), "sh-people", creators.map(creatorLink));
        group(tr("相關標籤", "Related tags"), "sh-facets", tags.map(choice));
        group(tr("系列", "Series"), "sh-facets", series.map(choice));
        group(tr("書籍", "Books"), "sh-titles", books.map((book) => bookLink(book, "suggest-item")));
        const total = creators.length + tags.length + series.length + books.length;
        if (data.unavailable || !total) {
            list.append(element("p", "sh-note", data.unavailable ?
                tr("建議未完整載入，仍可直接搜尋。", "Suggestions unavailable. You can still search.") :
                tr("沒有相符的建議", "No suggestions")));
        }
        const footer = element("div", "sh-footer");
        footer.append(button("sh-search", tr("查看「" + term + "」全部結果", "All results for “" + term + "”"),
            () => submit(term)));
        show([list, footer], tr("即時搜尋", "Suggestions") + " " + total);
    }

    async function json(url, options) {
        const response = await fetch(url, { cache: "no-store", ...options });
        if (!response.ok) throw new Error("Search request failed");
        return response.json();
    }

    async function openPreview(row, item, toggle, hover) {
        closePreview();
        const controller = new AbortController();
        const card = element("section", "sh-preview");
        preview = { controller, card, toggle };
        toggle.setAttribute("aria-expanded", "true");
        const count = tr("上次搜尋結果 · " + item.count + " 本", "Last search · " + item.count + " books");
        const grid = element("div", "sh-books", tr("載入中", "Loading"));
        const summary = row.querySelector(".sh-summary");
        if (summary && summary.scrollHeight > summary.clientHeight + 1) {
            card.append(element("div", "sh-criteria", item.query));
        }
        card.append(element("strong", "sh-count", count), grid,
            button("sh-more", tr("查看全部搜尋結果 →", "View all results →"), () => replaySearch(item)));
        const bounds = panel.getBoundingClientRect();
        const room = document.documentElement.clientWidth - bounds.right;
        const floating = (hover || window.matchMedia("(hover: hover)").matches) && room >= 350 &&
            window.innerHeight - bounds.top > (card.querySelector(".sh-criteria") ? 450 : 350);
        if (floating) {
            card.classList.add("sh-floating");
            card.style.width = Math.min(420, room - 20) + "px";
        }
        row.append(card);
        const reveal = () => {
            if (floating) {
                card.style.top = Math.max(0, Math.min(row.getBoundingClientRect().top,
                    window.innerHeight - card.offsetHeight - 8) - bounds.top) + "px";
            } else {
                card.scrollIntoView({ block: "nearest" });
            }
        };
        reveal();
        try {
            const { books } = await json(historyURL + "/" + item.id + "/preview", { signal: controller.signal });
            if (controller.signal.aborted) return;
            grid.replaceChildren(...books.map((book) => bookLink(book, "sh-book")));
            if (!books.length) grid.textContent = tr("沒有可預覽的書籍", "No books to preview");
        } catch (error) {
            if (controller.signal.aborted) return;
            grid.textContent = tr("預覽暫時無法使用", "Preview unavailable");
        }
        reveal();
    }

    function historyRow(item, previews) {
        const row = element("div", "sh-row");
        const replay = button("sh-replay", "", () => replaySearch(item));
        const clock = element("span", "glyphicon glyphicon-time");
        clock.setAttribute("aria-hidden", "true");
        const semantic = item.mode === "ai";
        const advanced = item.mode === "advanced";
        const term = element("span", advanced ? "sh-term sh-summary" : "sh-term", item.query);
        if (advanced && !previews) term.classList.add("sh-full");
        replay.append(clock, term);
        if (!semantic) {
            const badge = element("span", "sh-mode", advanced ? tr("進階", "Advanced") : tr("關鍵字", "Keyword"));
            if (advanced) badge.classList.add("sh-advanced");
            replay.append(badge);
        }
        row.append(replay);
        if (previews) {
            const toggle = iconButton("sh-toggle", "chevron-down", tr("預覽", "Preview") + " " + item.query, () => {
                if (preview?.toggle === toggle) closePreview();
                else openPreview(row, item, toggle, false);
            });
            toggle.setAttribute("aria-expanded", "false");
            row.append(toggle);
            replay.addEventListener("pointerenter", (event) => {
                if (event.pointerType !== "mouse") return;
                clearTimeout(enterTimer);
                if (preview?.toggle === toggle) return;
                enterTimer = setTimeout(() => openPreview(row, item, toggle, true), 300);
            });
            replay.addEventListener("pointerleave", () => clearTimeout(enterTimer));
            row.addEventListener("pointerenter", () => {
                if (preview?.toggle === toggle) clearTimeout(leaveTimer);
            });
            row.addEventListener("pointerleave", (event) => {
                if (event.pointerType === "mouse" && preview?.toggle === toggle) {
                    // Closing the old card must not cancel the next row's hover.
                    leaveTimer = setTimeout(() => closePreview(false), 150);
                }
            });
        }
        row.append(iconButton("sh-remove", "remove", tr("刪除", "Remove") + " " + item.query,
            () => save("/" + item.id, "DELETE")));
        return row;
    }

    function showHistory(data, preferences = false) {
        const header = element("div", "sh-header");
        const list = element("div", "sh-scroll");
        const heading = preferences ? settings : recent;
        header.append(element("strong", "sh-label", heading));
        if (data.items.length || (preferences && !data.enabled)) {
            const clear = button("sh-clear", clearText, () => {
                if (clear.classList.contains("sh-confirm")) {
                    save("", "DELETE");
                    return;
                }
                clear.textContent = tr("確認清除？", "Confirm clear?");
                clear.classList.add("sh-confirm");
                confirmation = setTimeout(() => {
                    clear.classList.remove("sh-confirm");
                    clear.textContent = clearText;
                }, 3000);
            });
            header.append(clear);
        }
        header.append(iconButton("sh-settings", preferences ? "arrow-left" : "cog", preferences ? recent : settings, () => {
            closePreview();
            clearTimeout(confirmation);
            showHistory(data, !preferences);
            panel.querySelector(".sh-settings").focus();
        }));
        if (preferences) {
            for (const [key, label] of [["enabled", tr("記錄搜尋歷史", "Save search history")],
                ["previews", tr("搜尋歷史封面預覽", "Show cover previews")]]) {
                const option = element("label", "sh-option", label);
                const checkbox = element("input", "sh-" + key);
                checkbox.type = "checkbox";
                checkbox.checked = data[key];
                checkbox.addEventListener("change", () => save("", "POST", { [key]: checkbox.checked }));
                option.append(checkbox);
                list.append(option);
            }
            list.append(element("p", "sh-note", tr("帳號同步，最多保留最近 50 筆。", "Synced across your devices. Up to 50 recent searches.")));
        } else if (!data.enabled || !data.items.length) {
            list.append(element("p", "sh-note", data.enabled ? tr("尚無搜尋紀錄", "No recent searches") :
                tr("搜尋歷史已關閉", "Search history is off")));
        } else {
            const rows = expanded ? data.items : data.items.slice(0, 8);
            rows.forEach((item) => list.append(historyRow(item, data.previews)));
            if (data.items.length > 8) {
                list.append(button("sh-all", expanded ? tr("收合", "Show less") : tr("查看全部搜尋紀錄", "View all searches"), () => {
                    closePreview();
                    clearTimeout(confirmation);
                    expanded = !expanded;
                    showHistory(data);
                    panel.querySelector(".sh-all").focus({ preventScroll: true });
                }));
            }
        }
        show([header, list], heading);
    }

    async function save(path, method, body) {
        if (saving) return;
        const signal = request.signal;
        closePreview();
        const preference = panel.querySelector(".sh-option");
        const offset = panel.querySelector(".sh-scroll").scrollTop;
        const active = document.activeElement;
        const removeIndex = Array.from(panel.querySelectorAll(".sh-remove")).indexOf(active);
        panel.querySelectorAll("input, button").forEach((el) => {
            el.disabled = true;
        });
        try {
            saving = json(historyURL + path, {
                method,
                headers: { "X-CSRFToken": form.elements.csrf_token.value, "Content-Type": "application/json" },
                body: JSON.stringify(body)
            });
            const data = await saving;
            if (signal.aborted) return;
            showHistory(data, Boolean(preference));
            panel.querySelector(".sh-scroll").scrollTop = offset;
            const previous = removeIndex >= 0 ? panel.querySelectorAll(".sh-remove")[removeIndex] :
                Array.from(panel.querySelectorAll("input, button")).find((el) => el.className === active.className);
            (previous || panel.querySelector(".sh-settings")).focus({ preventScroll: true });
        } catch (error) {
            if (!signal.aborted) show([element("p", "sh-note", unavailable)], unavailable);
        } finally {
            saving = null;
        }
    }

    async function load(term, signal) {
        try {
            if (term) {
                const url = getPath() + "/ajax/suggest?q=" + encodeURIComponent(term) + "&limit=8&groups=1";
                const data = await json(url, { signal });
                if (!signal.aborted) showSuggestions(term, data);
            } else if (historyURL) {
                await saving;
                if (signal.aborted) return;
                const data = await json(historyURL, { signal });
                if (!signal.aborted) showHistory(data);
            }
        } catch (error) {
            if (signal.aborted) return;
            if (term) showSuggestions(term, { unavailable: true });
            else show([element("p", "sh-note", unavailable)], unavailable);
        }
    }

    function refresh(delay = 0) {
        dismiss();
        if (composing) return;
        expanded = false;
        const term = input.value.trim();
        request = new AbortController();
        if (term && delay) debounce = setTimeout(() => load(term, request.signal), delay);
        else load(term, request.signal);
    }

    input.addEventListener("compositionstart", () => {
        composing = true;
        dismiss();
    });
    input.addEventListener("compositionend", () => {
        composing = false;
        if (document.activeElement === input) refresh(200);
    });
    input.addEventListener("focus", () => {
        if (!returningFocus) refresh();
    });
    input.addEventListener("click", () => {
        if (panel.hidden && request?.signal.aborted) refresh();
    });
    input.addEventListener("input", () => refresh(200));
    form.addEventListener("submit", (event) => {
        if (composing || !input.value.trim()) {
            event.preventDefault();
            input.focus();
        } else {
            dismiss();
        }
    });

    form.addEventListener("keydown", (event) => {
        if (composing || event.isComposing || event.keyCode === 229) return;
        if (event.key === "Escape" || (event.key === "ArrowLeft" && preview)) {
            event.preventDefault();
            if (preview) {
                closePreview();
            } else {
                returningFocus = true;
                input.focus({ preventScroll: true });
                returningFocus = false;
                dismiss();
            }
            return;
        }
        if (event.target !== input) return;
        const choice = items[current];
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            if (panel.hidden) {
                refresh();
                return;
            }
            closePreview();
            choice?.classList.remove("active");
            current = Math.max(-1, Math.min(items.length - 1, current + (event.key === "ArrowDown" ? 1 : -1)));
            const next = items[current];
            next?.classList.add("active");
            next?.scrollIntoView({ block: "nearest" });
            status.textContent = next?.textContent || "";
        } else if (choice && event.key === "Enter") {
            event.preventDefault();
            choice.click();
        } else if (choice && event.key === "ArrowRight") {
            const toggle = choice.parentElement.querySelector(".sh-toggle");
            if (toggle) {
                event.preventDefault();
                if (preview?.toggle !== toggle) toggle.click();
            }
        }
    });

    function outside(event) {
        if (!form.contains(event.target)) dismiss();
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    window.addEventListener("pagehide", dismiss);
    window.addEventListener("resize", () => {
        if (preview?.card.classList.contains("sh-floating")) closePreview();
        fitPanel();
    });
    window.visualViewport?.addEventListener("resize", fitPanel);
    window.visualViewport?.addEventListener("scroll", fitPanel);
}());
