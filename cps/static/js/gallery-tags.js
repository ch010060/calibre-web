/* eslint-env es2021 */
/* The gallery reuses the advanced form's tag IDs, account rules, counts and preset API. */
window.initGalleryTags = function () {
    const root = document.getElementById("gallery-tags");
    const csrf = document.querySelector("meta[name=personal-shelves-url]")?.dataset.csrf;
    if (!root || root.dataset.initialized || !csrf || !root.dataset.tags || !window.HTMLDialogElement) return;
    let data = JSON.parse(root.dataset.tags);
    if (!data?.tags?.length) return;
    root.dataset.initialized = "true";
    const links = new Map(Array.from(document.querySelectorAll(".tags a[data-tag-id]"),
        (a) => [a.dataset.tagId, a.href]));
    const tw = document.documentElement.lang.startsWith("zh");
    const t = (zh, en) => tw ? zh : en;
    const selected = new Map();
    let tags;
    const collisions = new Set();
    const grouped = t("標籤分組", "Group tags");
    const combine = t("組合搜尋", "Combine tags");
    let combining, exclude, revealed, request, debounce, counts, initial, saving = false;

    function el(name, cls, ...children) {
        const node = document.createElement(name);
        if (cls) node.className = "gt-" + cls;
        node.append(...children);
        return node;
    }

    function button(label, action, cls) {
        const b = el("button", cls, label);
        b.type = "button";
        b.addEventListener("click", action);
        return b;
    }

    function link(tag, compact) {
        const collision = compact && collisions.has(tag.label);
        const label = collision ? tag.group + ":" + tag.label : tag.label;
        // Dialog counts include accepted matches even for a manual chip.
        if (tag.ai || (!compact && data.ai_url)) {
            const pending = tag.ai === "pending";
            const chip = button(label, () => {
                if (pending) change(tag, "accept");
                else postSearch({"include_tag": [tag.id], "ai_tags": "1"});
            }, "tag");
            chip.dataset.tag = tag.id;
            if (tag.ai) chip.classList.add("gt-ai");
            if (pending) chip.classList.add("gt-pending");
            const action = pending ? t("採用標籤", "Accept tag") : t("搜尋標籤", "Search tag");
            chip.title = action + " · " + tag.group + " · " + tag.label;
            chip.setAttribute("aria-label", chip.title);
            return chip;
        }
        const a = el("a", "tag", label);
        a.href = links.get(tag.id);
        if (window.frameElement) a.target = "_top";
        a.title = tag.group + " · " + tag.label;
        return a;
    }

    const dialog = el("dialog", "dialog");
    const heading = el("h1");
    heading.id = "gallery-tags-heading";
    dialog.setAttribute("aria-labelledby", heading.id);
    const close = button("×", () => dialog.close(), "close");
    close.setAttribute("aria-label", t("關閉", "Close"));
    const body = el("div", "body");
    const groups = el("div", "groups");
    const instructions = el("small");
    const warning = el("p", "error");
    warning.setAttribute("role", "alert");
    const foot = el("div", "foot");
    const clear = button("", () => {
        selected.clear();
        paint();
        update();
    }, "clear");
    const submit = button("", submitSearch, "primary");
    submit.setAttribute("aria-live", "polite");
    const name = el("input");
    name.placeholder = t("組合名稱", "Search name");
    name.setAttribute("aria-label", name.placeholder);
    name.maxLength = 80;
    name.required = true;
    const confirm = button(t("儲存", "Save"), saveSearch, "primary");
    const editor = el("div", "editor", name, confirm);
    const save = button(t("儲存組合", "Save search"), () => {
        editor.hidden = !editor.hidden;
        if (!editor.hidden) name.focus();
    }, "save");
    const status = el("p", "status");
    status.setAttribute("role", "status");
    const includeButton = button(t("＋ 包含全部", "+ Include all"), () => switchMode(false));
    const excludeButton = button(t("－ 排除任一", "− Exclude any"), () => switchMode(true));
    const modes = el("div", "modes", includeButton, excludeButton);
    const reveal = button("", () => {
        revealed = !revealed;
        paint();
    }, "show");
    const enter = button(combine, () => open(true), "primary");
    const all = button(grouped, () => open(false), "all");
    const searchButton = button(combine, () => open(true), "combine");
    const tools = el("div", "tools", all, searchButton);
    for (const [tool, path] of [
        [all, "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z"],
        [searchButton, "M14 10a6 6 0 1 1-12 0 6 6 0 1 1 12 0M22 14a6 6 0 1 1-12 0 6 6 0 1 1 12 0"]
    ]) {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        const line = document.createElementNS(svg.namespaceURI, "path");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("aria-hidden", "true");
        line.setAttribute("d", path);
        svg.append(line);
        tool.prepend(svg);
        tool.setAttribute("aria-haspopup", "dialog");
    }
    dialog.append(el("div", "heading", heading, close), body, warning, status, editor, foot);
    document.body.append(dialog);

    function values() {
        const filters = data.ai_url ? {"ai_tags": "1"} : {};
        selected.forEach((negative, id) => {
            const key = negative ? "exclude_tag" : "include_tag";
            if (!filters[key]) filters[key] = [];
            filters[key].push(id);
        });
        return filters;
    }

    async function api(payload, signal) {
        const response = await fetch(root.dataset.options, {
            method: "POST", credentials: "same-origin", signal,
            headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
            body: JSON.stringify(payload)
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || response.status);
        return result;
    }

    function cancelCounts() {
        clearTimeout(debounce);
        request?.abort();
    }

    // Group totals describe each tag on its own. A quick selection must not cancel this request.
    async function loadTotals() {
        initial?.abort();
        if (searchButton.disabled) return;
        initial = new AbortController();
        const {signal} = initial;
        try {
            const result = await api({action: "counts", values: values()}, signal);
            if (signal.aborted) return;
            counts = result.counts;
            groups.querySelectorAll("[data-count]").forEach((node) => {
                node.textContent = counts[node.dataset.count] || 0;
            });
        } catch (error) {
            if (!signal.aborted && !selected.size) {
                warning.textContent = t("無法取得標籤本數。", "Unable to count tags.");
            }
        }
    }

    function update() {
        cancelCounts();
        warning.textContent = status.textContent = "";
        editor.hidden = true;
        const n = selected.size;
        save.disabled = !n || saving;
        clear.disabled = !n;
        clear.textContent = t("清除 ", "Clear ") + n;
        submit.disabled = true;
        submit.textContent = n ? t("計算中…", "Counting…") : t("請選取標籤", "Select tags");
        if (!n) return;
        request = new AbortController();
        const {signal} = request;
        debounce = setTimeout(async () => {
            try {
                const result = await api({action: "counts", values: values()}, signal);
                if (signal.aborted) return;
                submit.disabled = false;
                submit.textContent = t("查看 " + result.total + " 本結果", "View results (" + result.total + ")");
            } catch (error) {
                if (signal.aborted) return;
                warning.textContent = t("無法取得本數，請重新開啟。", "Unable to count. Reopen to retry.");
                submit.textContent = t("暫時無法搜尋", "Search unavailable");
            }
        }, 140);
    }

    function submitSearch() {
        if (!selected.size || saving || submit.disabled) return;
        postSearch(values());
    }

    function postSearch(fields) {
        const form = el("form");
        form.method = "POST";
        form.action = root.dataset.search;
        if (window.frameElement) form.target = "_top";
        fields["csrf_token"] = [csrf];
        Object.keys(fields).forEach((key) => [].concat(fields[key]).forEach((value) => {
            const input = el("input");
            input.type = "hidden";
            input.name = key;
            input.value = value;
            form.append(input);
        }));
        document.body.append(form);
        form.submit();
        form.remove();
    }

    async function saveSearch() {
        if (saving || !selected.size || !name.reportValidity()) return;
        const selection = request;
        saving = true;
        save.disabled = confirm.disabled = true;
        warning.textContent = status.textContent = "";
        try {
            const result = await api({action: "save", values: values(), revision: data.revision,
                name: name.value, pinned: false});
            data.revision = result.personal.revision;
            if (selection.signal.aborted) return;
            editor.hidden = true;
            status.textContent = t("已儲存至進階搜尋", "Saved in advanced search");
            name.value = "";
        } catch (error) {
            if (!selection.signal.aborted) warning.textContent = error.message || t("儲存失敗", "Unable to save");
        } finally {
            saving = confirm.disabled = false;
            save.disabled = !selected.size;
        }
    }

    function switchMode(negative) {
        exclude = negative;
        includeButton.setAttribute("aria-pressed", String(!exclude));
        excludeButton.setAttribute("aria-pressed", String(exclude));
    }

    function select(id) {
        if (selected.get(id) === exclude) selected.delete(id);
        else selected.set(id, exclude);
        paint();
        update();
    }

    function paint() {
        const active = document.activeElement?.dataset.tag;
        const y = body.scrollTop;
        groups.replaceChildren();
        const rows = new Map();
        let hidden = 0;
        for (const tag of tags) {
            // Suggestions are actionable in the browser but never search criteria.
            if (combining && tag.ai === "pending") continue;
            if (tag.hidden) hidden++;
            if (tag.hidden && !revealed && !selected.has(tag.id)) continue;
            if (!rows.has(tag.group)) {
                const cells = el("div", "cells");
                const label = tag.group === "未分組" ? t("未分組", "Other") : tag.group;
                groups.append(el("div", "row", el("h2", "", label), cells));
                rows.set(tag.group, cells);
            }
            const cell = combining ? button(tag.label, () => select(tag.id), "tag") : link(tag, false);
            cell.dataset.tag = tag.id;
            if (tag.pinned) cell.classList.add("gt-pin");
            if (combining) {
                if (tag.ai) cell.classList.add("gt-ai");
                cell.setAttribute("aria-pressed", String(selected.has(tag.id)));
                if (selected.has(tag.id)) {
                    const negative = selected.get(tag.id);
                    cell.classList.add(negative ? "gt-no" : "gt-yes");
                    cell.prepend(negative ? "− " : "✓ ");
                    cell.setAttribute("aria-label", (negative ? t("排除 ", "Exclude ") :
                        t("包含 ", "Include ")) + tag.group + " " + tag.label);
                }
            }
            if (tag.ai !== "pending") {
                const count = el("small", "", counts ? counts[tag.id] || 0 : "");
                count.dataset.count = tag.id;
                cell.append(count);
            }
            rows.get(tag.group).append(cell);
        }
        if (!rows.size) groups.append(t("此書標籤已全部隱藏。", "All tags are hidden."));
        reveal.textContent = revealed ? t("收合已隱藏標籤", "Collapse hidden tags") :
            t("顯示已隱藏的 " + hidden + " 個標籤", "Show hidden tags (" + hidden + ")");
        reveal.hidden = !hidden;
        if (!combining) {
            instructions.textContent = groups.querySelector(".gt-pending") ?
                t("點虛線框可採用，其餘可查看相關書籍。", "Accept a dashed tag or select another to browse books.") :
                t("點標籤查看相關書籍，數字為符合的本數。", "Select a tag to see its books. Counts are per tag.");
            foot.replaceChildren(enter);
            appendUndo(foot, revealed);
        }
        if (active) groups.querySelector(`[data-tag="${active}"]`)?.focus({preventScroll: true});
        body.scrollTop = y;
    }

    function open(search) {
        if (root.hasAttribute("aria-busy")) return;
        combining = search;
        heading.textContent = search ? combine : grouped;
        body.replaceChildren();
        const title = document.getElementById("title")?.textContent.trim();
        const details = el("div", "book");
        if (title) details.append(el("strong", "", title));
        details.append(instructions);
        const intro = el("div", "intro", details);
        const source = document.getElementById("detailcover");
        if (source?.naturalWidth) {
            const cover = el("img");
            cover.alt = "";
            cover.src = source.currentSrc;
            intro.prepend(cover);
        }
        body.append(intro);
        if (search) {
            instructions.textContent = t("選取標籤，再點一次可取消。", "Select a tag again to remove it.");
            switchMode(false);
            body.append(modes);
            foot.replaceChildren(clear, save, submit);
        }
        body.append(groups, reveal);
        paint();
        update();
        if (!dialog.open) {
            dialog.showModal();
            loadTotals();
        }
        if (search) includeButton.focus();
    }

    dialog.addEventListener("close", () => {
        cancelCounts();
        initial?.abort();
        foot.replaceChildren();
        selected.clear();
        name.value = "";
        revealed = false;
        counts = null;
    });
    const feedback = el("div", "feedback");
    feedback.setAttribute("role", "alert");
    const undo = new Map();

    function appendUndo(container, showHidden = false) {
        if (!data.can_edit) return;
        let last;
        for (const [id, version] of undo) {
            const accepted = tags.find((tag) => tag.id === id && tag.ai === "accepted" && tag.version === version);
            if (!accepted) undo.delete(id);
            else if (!accepted.hidden || showHidden) last = accepted;
        }
        if (last) {
            const revert = button(t("復原", "Undo"), () => change(last, "undo"), "undo");
            revert.setAttribute("aria-label", revert.textContent + " " + last.label);
            container.append(revert);
        }
    }

    async function change(tag, action) {
        if (!data.can_edit || !data.ai_url || root.hasAttribute("aria-busy")) return;
        root.setAttribute("aria-busy", "true");
        warning.textContent = feedback.textContent = "";
        const controls = [...root.querySelectorAll("button:enabled"),
            ...dialog.querySelectorAll("button:enabled:not(.gt-close)")];
        for (const b of controls) b.disabled = true;
        try {
            const response = await fetch(data.ai_url, {
                method: "POST", credentials: "same-origin",
                headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
                body: JSON.stringify({id: tag.id, version: tag.version, action})
            });
            const result = await response.json();
            if ((!response.ok && response.status !== 409) || !Array.isArray(result.tags)) throw new Error();
            data = result;
            if (response.status === 409) {
                (dialog.open ? warning : feedback).textContent = t("標籤已變更，請重新確認。", "Tags changed. Please check again.");
            } else if (action === "accept") {
                const current = data.tags.find((item) => item.id === tag.id && item.ai === "accepted");
                if (current) undo.set(tag.id, current.version);
            }
            render();
            if (dialog.open) {
                counts = null;
                paint();
                loadTotals();
            }
        } catch {
            (dialog.open ? warning : feedback).textContent = t("無法更新標籤，請重試。", "Unable to update tags. Please retry.");
        } finally {
            root.removeAttribute("aria-busy");
            for (const b of controls) b.disabled = false;
            syncSearchButtons();
            if (document.activeElement === document.body || dialog.open) {
                const scope = dialog.open ? groups : root;
                const target = Array.from(scope.querySelectorAll("[data-tag]")).find((b) => b.dataset.tag === tag.id);
                target?.focus({preventScroll: true});
            }
        }
    }

    function syncSearchButtons() {
        enter.disabled = searchButton.disabled = !tags.some((tag) => tag.ai !== "pending");
    }

    function render() {
        tags = data.tags.filter((tag) => tag.ai ? tag.ai === "accepted" ||
            (tag.ai === "pending" && data.can_edit) : links.has(tag.id));
        const visible = tags.filter((tag) => !tag.hidden);
        const labels = new Set();
        collisions.clear();
        for (const {label} of visible) {
            if (labels.has(label)) collisions.add(label);
            labels.add(label);
        }
        root.replaceChildren();
        syncSearchButtons();
        if (tags.length) root.append(tools);
        for (const ai of [false, true]) {
            const source = visible.filter((tag) => !!tag.ai === ai);
            if (!source.length) continue;
            const row = el("div", ai ? "suggestions" : "chips", ...source.map((tag) => link(tag, true)));
            row.setAttribute("role", "group");
            row.setAttribute("aria-label", ai ? t("AI 辨識標籤", "AI tags") : t("自訂標籤", "Custom tags"));
            if (ai) appendUndo(row);
            root.append(row);
        }
        if (root.childElementCount || feedback.textContent) root.append(feedback);
    }

    render();
};
