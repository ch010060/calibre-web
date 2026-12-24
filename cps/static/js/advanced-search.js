/* eslint-env es2021 */
(function () {
    "use strict";

    const page = document.querySelector(".as-page");
    const get = (id) => document.getElementById(id);
    const form = get("search");
    const {tags, personal} = JSON.parse(get("as-data").textContent);
    const tw = page.dataset.zh === "1";
    const t = (zh, en) => tw ? zh : en;
    const fmt = (n) => n.toLocaleString();
    const normalize = (s) => s.normalize("NFKC").trim().toLowerCase();
    const collator = new Intl.Collator(tw ? "zh-Hant" : navigator.language,
        {numeric: true, sensitivity: "base"});
    const byId = new Map(tags.map((tag) => [tag.id, tag]));
    const labels = new Map();
    for (const tag of tags) {
        const key = normalize(tag.label);
        labels.set(key, (labels.get(key) || 0) + 1);
    }
    const keys = ["include_tag", "exclude_tag"];
    const ai = get("as-ai");
    const scope = get("ai_tags");
    const selected = keys.map((key) => Array.from(get(key).selectedOptions, (option) => option.value));
    const narrow = window.matchMedia("(max-width: 1440px)");
    let exclude = false;
    let showHidden = false;
    let expanded = false;
    let group = "";
    let limit = 20;
    let ordering = null;
    let counts = null;
    let libraryTotal = null;
    let timer;
    let request;
    let sequence = 0;
    let loading = false;

    async function api(payload, signal) {
        const response = await fetch(page.dataset.api, {
            method: "POST", signal, cache: "no-store",
            headers: {"X-CSRFToken": form.elements.csrf_token.value, "Content-Type": "application/json"},
            body: JSON.stringify(payload)
        });
        const json = await response.json().catch(() => null);
        if (!response.ok || !json) {
            throw new Error((json && json.error) || t("無法取得資料，請重整頁面再試。", "Could not load data. Please refresh."));
        }
        return json;
    }

    function values() {
        const term = {};
        for (const [name, raw] of new FormData(form)) {
            if (name === "csrf_token" || keys.includes(name) || !raw.trim()) continue;
            if (/^(include|exclude)_/.test(name)) {
                if (!term[name]) term[name] = [];
                term[name].push(raw);
            } else {
                term[name] = raw.trim();
            }
        }
        keys.forEach((key, index) => {
            if (selected[index].length) term[key] = selected[index].slice();
        });
        return term;
    }

    function syncTags() {
        if (ai) {
            scope.disabled = !selected.some((list) => list.length);
            scope.value = ai.checked ? "1" : "0";
        }
        keys.forEach((key, index) => {
            const active = new Set(selected[index]);
            for (const option of get(key).options) {
                if (option.selected !== active.has(option.value)) option.selected = !option.selected;
            }
        });
    }

    // A saved combination may have been changed on another device since this page loaded.
    // Validate the entire set before changing any control or initiating a direct search.
    function canLoad(key, value) {
        if (key === "ai_tags") return ai && (value === "1" || value === "0");
        const field = form.elements.namedItem(key);
        if (!field || !field.name || key === "csrf_token" || field.disabled) return false;
        if (field.options) {
            const options = new Set(Array.from(field.options, (option) => option.value));
            return field.multiple ? Array.isArray(value) && value.every((v) => options.has(v)) : options.has(value);
        }
        const probe = field.cloneNode();
        probe.value = value;
        return probe.value === value && probe.validity.valid;
    }

    function load(term) {
        if (!Object.entries(term).every(([key, value]) => canLoad(key, value))) {
            throw new Error(t("部分條件已變更，請重新整理後再載入。", "Some filters changed. Reload this page and try again."));
        }
        loading = true;
        try {
            for (const field of form.querySelectorAll("input[name], select[name]")) {
                const key = field.name;
                if (key === "csrf_token" || keys.includes(key)) continue;
                if (field.multiple) {
                    $(field).selectpicker("val", term[key] || []);
                } else if (field.matches("#bookAuthor, #publisher") && $.fn.typeahead) {
                    $(field).typeahead("val", term[key] || "");
                } else {
                    field.value = term[key] || "";
                }
            }
            keys.forEach((key, index) => {
                selected[index] = (term[key] || []).map(String);
            });
            // Saved searches from before AI tags matched only library tags.
            if (ai) ai.checked = term.ai_tags === "1" || !selected.some((list) => list.length);
        } finally {
            loading = false;
        }
        syncTags();
        get("as-extra").open = Array.from(get("as-extra").querySelectorAll("[name]")).some((el) => el.value);
        get("as-find").value = "";
        showHidden = expanded = exclude = false;
        group = "";
        ordering = null;
        limit = 20;
        update();
    }

    const app = window.advancedSearch = {
        form, tags, personal, tw, api, values, load, count: () => counts && counts.total,
        refresh: () => {
            showHidden = false;
            expanded = false;
            render();
        }
    };

    function element(name, text, css) {
        const el = document.createElement(name);
        if (text !== null) el.textContent = text;
        if (css) el.className = css;
        return el;
    }

    function button(text, css) {
        const item = element("button", text, css);
        item.type = "button";
        return item;
    }

    function setAvailability(item) {
        item.disabled = Boolean(counts && !counts.counts[item.dataset.tag]);
    }

    function tagButton(tag, pinned) {
        const included = selected[0].includes(tag.id);
        const excluded = selected[1].includes(tag.id);
        const state = included ? " as-plus" : excluded ? " as-minus" : pinned ? " as-pinned" : "";
        const item = button("", "as-tag" + state);
        item.dataset.tag = tag.id;
        item.title = tag.name;
        item.setAttribute("aria-label", (included ? t("包含 ", "Include ") : excluded ? t("排除 ", "Exclude ") : "") + tag.name);
        item.setAttribute("aria-pressed", String(included || excluded));
        const mark = included ? "✓" : excluded ? "−" : pinned ? "★" : "";
        if (mark) item.append(element("span", mark, "as-mark"));
        const ambiguous = labels.get(normalize(tag.label)) > 1;
        const label = ambiguous && (pinned || !group) ? tag.name : tag.label;
        item.append(element("span", label));
        if (!included && !excluded) setAvailability(item);
        return item;
    }

    function renderChooser() {
        const personal = app.personal || {};
        const inScope = (tag) => ai?.checked || tag.manualCount !== 0;
        const pins = (personal.pins || []).map((id) => byId.get(id)).filter((tag) => tag && inScope(tag));
        const hidden = new Set(personal.hidden || []);
        const pinLimit = narrow.matches ? 8 : 10;
        const shownPins = pins.slice(0, expanded ? pins.length : pinLimit);
        const pinned = new Set(shownPins.map((tag) => tag.id));
        const available = tags.filter((tag) => inScope(tag) && (showHidden || !hidden.has(tag.id) || pinned.has(tag.id)
            || selected.some((list) => list.includes(tag.id))));
        const groups = Array.from(new Set(available.map((tag) => tag.group)));
        const search = normalize(get("as-find").value);
        if (!groups.includes(group)) group = "";
        get("as-expand").hidden = pins.length <= pinLimit;
        get("as-expand").textContent = expanded ? t("收合 ⌃", "Less") : t("展開全部 ⌄", "Show all");
        get("as-pins").hidden = !pins.length || Boolean(search);
        get("as-pin-grid").replaceChildren(...shownPins.map((tag) => tagButton(tag, true)));
        if (get("as-show")) {
            get("as-show").hidden = hidden.size === 0;
            get("as-show").textContent = showHidden ? t("收起已隱藏標籤", "Hide filtered tags")
                : t("已隱藏 " + hidden.size + " 個 · 暫時顯示", "Show " + hidden.size + " hidden tags");
        }
        for (const el of page.querySelectorAll("[data-mode]")) {
            el.setAttribute("aria-pressed", String(exclude === (el.dataset.mode === "exclude")));
        }
        get("as-groups").replaceChildren(...["", ...groups].map((name) => {
            const item = button(name || t("全部", "All"), "as-btn");
            item.dataset.group = name;
            item.setAttribute("aria-pressed", String(name === group));
            return item;
        }));
        get("as-category").textContent = search ? t("搜尋結果", "Results") : group || t("瀏覽標籤", "Browse tags");
        const sort = get("as-sort").value;
        // Freeze ordering while counts change so the next tap stays on the intended tag.
        if (!ordering && counts) ordering = counts.counts;
        const rank = (tag) => ordering ? ordering[tag.id] || 0 : ai?.checked ? tag.count : tag.manualCount ?? tag.count;
        const list = available.filter((tag) => (!group || group === tag.group)
            && (search || group || !pinned.has(tag.id))
            && (!search || normalize(tag.name).includes(search)));
        list.sort((a, b) => {
            const diff = sort === "name" ? 0 : (rank(a) - rank(b)) * (sort === "asc" ? 1 : -1);
            return diff || collator.compare(a.label, b.label) || collator.compare(a.name, b.name);
        });
        get("as-empty").hidden = list.length > 0;
        get("as-results").replaceChildren(...list.slice(0, limit).map((tag) => tagButton(tag, false)));
        get("as-more").hidden = list.length <= 20;
        get("as-more").textContent = list.length <= limit ? t("收合", "Less")
            : t("顯示更多（還有 " + (list.length - limit) + " 個）", "Show more (" + (list.length - limit) + ")");
        get("as-more").dataset.remaining = String(Math.max(0, list.length - limit));
    }

    function caption(id) {
        const tag = byId.get(id);
        return tag ? tag.name : t("失效標籤", "Unavailable");
    }

    function renderSummary() {
        selected.forEach((ids, index) => {
            const box = get(index ? "as-excluded" : "as-included");
            box.replaceChildren(...ids.map((id) => {
                const item = button((index ? "− " : "＋ ") + caption(id) + " ×", "as-tag " + (index ? "as-minus" : "as-plus"));
                item.dataset.remove = id;
                item.setAttribute("aria-label", t("移除 ", "Remove ") + caption(id));
                return item;
            }));
            if (!ids.length) box.append(element("span", t("不限", "Any"), "as-caption"));
        });
        renderTotals();
    }

    function renderTotals() {
        const total = counts ? fmt(counts.total) : "—";
        get("as-total").textContent = total;
        get("as-total-base").textContent = libraryTotal === null ? "" : " / " + fmt(libraryTotal) + t(" 本", " books");
        get("adv_submit").textContent = !counts ? t("搜尋", "Search") : t("查看 " + total + " 本書", "View " + total + " books");
        const steps = get("as-steps");
        steps.replaceChildren();
        const ids = selected[0].concat(selected[1]);
        if (counts && ids.length) {
            counts.steps.forEach((n, i) => {
                const minus = i > selected[0].length;
                const row = element("div", null, minus ? "as-negative" : i ? "as-positive" : "");
                const text = i ? (minus ? "− " : "＋ ") + caption(ids[i - 1])
                    : counts.steps[0] === libraryTotal ? t("全書庫", "Library") : t("其他條件", "Filters");
                const bar = element("progress", null);
                bar.max = counts.steps[0] || 1;
                bar.value = n;
                row.title = text;
                row.append(element("span", text), bar, element("b", fmt(n)));
                steps.append(row);
            });
        }
    }

    function render() {
        const focused = document.activeElement;
        const holder = focused && focused.parentElement;
        renderChooser();
        renderSummary();
        if (holder && !focused.isConnected) {
            const target = Array.from(holder.children).find((item) => item.tagName === "BUTTON" &&
                ["group", "tag", "remove"].some((key) => key in focused.dataset && focused.dataset[key] === item.dataset[key]));
            if (target) target.focus({preventScroll: true});
        }
    }

    function updateNumbers() {
        // Keep buttons under the pointer intact until the next intentional list change.
        page.querySelectorAll("[data-tag][aria-pressed=false]").forEach(setAvailability);
        renderTotals();
    }

    function rangeError(start, end, message) {
        const reversed = get(start).valueAsNumber > get(end).valueAsNumber;
        get(end).setCustomValidity(reversed ? message : "");
        return reversed ? message : "";
    }

    function update(delay = 0) {
        const ticket = ++sequence;
        clearTimeout(timer);
        if (request) request.abort();
        counts = null;
        const dates = rangeError("publishstart", "publishend", t("出版日期範圍顛倒。", "Check publication dates."));
        const ratings = rangeError("ratinghigh", "ratinglow", t("最低評分不可高於最高評分。", "Check rating limits."));
        get("as-status").textContent = dates || ratings;
        if (delay) updateNumbers();
        else render();
        if (dates || ratings || form.querySelector("[name]:invalid")) return;
        timer = setTimeout(async () => {
            const term = values();
            const extra = Object.keys(term).filter((key) => get("as-extra").contains(form.elements.namedItem(key)));
            get("as-extra-count").textContent = extra.length ? "(" + extra.length + ")" : "";
            request = new AbortController();
            try {
                const filters = ai ? {...term, [scope.name]: scope.value} : term;
                const result = await api({action: "counts", values: filters}, request.signal);
                if (ticket !== sequence) return;
                counts = result;
                if (!Object.keys(term).length) libraryTotal = result.total;
                updateNumbers();
            } catch (error) {
                if (ticket !== sequence) return;
                get("as-status").textContent = error.message;
            }
        }, delay);
    }

    function browse() {
        limit = 20;
        ordering = null;
        render();
    }

    function toggle(id) {
        const existing = selected.find((list) => list.includes(id));
        if (existing) existing.splice(existing.indexOf(id), 1);
        else selected[exclude ? 1 : 0].push(id);
        syncTags();
        update();
    }

    form.addEventListener("click", (event) => {
        const item = event.target.closest("button");
        if (!item) return;
        const data = item.dataset;
        if (data.tag || data.remove) {
            toggle(data.tag || data.remove);
        } else if (data.mode) {
            exclude = data.mode === "exclude";
            render();
        } else if ("group" in data) {
            group = data.group;
            browse();
        } else if (item.id === "as-expand") {
            expanded = !expanded;
            render();
        } else if (item.id === "as-show") {
            showHidden = !showHidden;
            browse();
        } else if (item.id === "as-more") {
            limit = data.remaining === "0" ? 20 : limit + 80;
            render();
        }
    });
    form.addEventListener("reset", () => {
        setTimeout(() => load({}), 0);
    });
    form.addEventListener("invalid", (event) => {
        if (get("as-extra").contains(event.target)) get("as-extra").open = true;
    }, true);
    get("as-find").addEventListener("input", browse);
    get("as-find").addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.isComposing) event.preventDefault();
    });
    get("as-sort").addEventListener("change", browse);
    let lastInput;
    $(form).on("input change typeahead:select typeahead:selected typeahead:autocomplete", "[name]", (event) => {
        const field = event.target;
        if (loading || field.form !== form) return;
        // A trailing change on blur must not redraw the submit button mid-tap in WebKit.
        const duplicate = event.type === "change" && lastInput && lastInput.field === field &&
            lastInput.value === field.value;
        lastInput = event.type === "input" && field.tagName === "INPUT" ? {field, value: field.value} : null;
        if (!duplicate) update(180);
    });
    form.addEventListener("focusout", () => {
        lastInput = null;
    });
    narrow.addEventListener("change", render);
    if (ai) {
        syncTags();
        ai.addEventListener("change", () => {
            ordering = null;
            syncTags();
            update();
        });
    }
    get("as-native").hidden = true;
    get("as-chooser").hidden = false;
    update();
})();
