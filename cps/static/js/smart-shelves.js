(function initSmartShelves() {
    "use strict";
    const editorURL = document.currentScript.dataset.editor;
    const meta = document.querySelector("meta[name=\"personal-shelves-url\"]");
    const t = (tw, en) => meta.dataset.zh === "1" ? tw : en;
    const unavailable = t("暫時無法載入，請重新整理。", "Unable to load. Refresh and retry.");
    const invalid = t("請確認篩選範圍及進階條件是否仍有效。", "Check ranges and selected criteria.");
    const quickKeys = ["quick", "read_state", "stars", "book_lang"];
    const fields = [...quickKeys, "min_pages", "max_pages", "added_days", "later_days"];
    const flags = ["favorite", "later", "pages_saved", "multi_author"];
    const multiple = /^(include|exclude)_/;
    const node = (tag, content) => {
        const el = document.createElement(tag);
        el.textContent = content;
        return el;
    };

    async function fragment(url, selector) {
        const response = await fetch(url, {cache: "no-store"});
        if (!response.ok || response.redirected) throw new Error(unavailable);
        const template = document.createElement("template");
        template.innerHTML = await response.text();
        const result = template.content.querySelector(selector);
        if (!result) throw new Error(unavailable);
        return result;
    }

    async function post(url, payload, signal) {
        const response = await fetch(url, {method: "POST", signal,
            headers: {"Content-Type": "application/json", "X-CSRFToken": meta.dataset.csrf},
            body: JSON.stringify(payload)});
        if (response.status === 409) throw new Error(t("已有同名書架。", "Name already in use."));
        if (response.status === 400) throw new Error(invalid);
        if (!response.ok || response.redirected) throw new Error(unavailable);
        return response.json();
    }

    function readAdvanced(form) {
        const values = {};
        for (const [key, value] of new FormData(form)) {
            if (key === "csrf_token" || !value.trim()) continue;
            if (multiple.test(key)) {
                if (!values[key]) values[key] = [];
                values[key].push(value);
            } else {
                values[key] = value;
            }
        }
        return values;
    }

    // Render a bounded list even when the shared library contains thousands of tags.
    function picker(select, title, values, changed) {
        const key = select.name;
        const options = new Map(Array.from(select.options, (opt) => [opt.value, opt.textContent.trim()]));
        const box = node("div", "");
        const chips = node("div", "");
        const filter = node("input", "");
        const menu = node("select", "");
        filter.type = "search";
        filter.placeholder = title;
        filter.setAttribute("aria-label", title);
        menu.setAttribute("aria-label", title);
        box.append(chips, filter, menu);
        function render() {
            const selected = values[key] || [];
            chips.replaceChildren();
            for (const code of selected) {
                const button = node("button", (options.get(code) || t("已失效", "Unavailable")) + " ×");
                button.type = "button";
                button.addEventListener("click", () => {
                    values[key] = selected.filter((x) => x !== code);
                    if (!values[key].length) delete values[key];
                    if (key.endsWith("_shelf") && values.shelf_uuids) delete values.shelf_uuids[code];
                    render();
                    changed();
                });
                chips.append(button);
            }
            const term = filter.value.trim().toLowerCase();
            menu.replaceChildren(new Option(t("選取", "Choose"), ""));
            for (const [code, name] of options) {
                if (!selected.includes(code) && name.toLowerCase().includes(term)) menu.add(new Option(name, code));
                if (menu.length > 60) {
                    menu.options[0].text = t("輸入文字以縮小範圍", "Type to narrow choices");
                    break;
                }
            }
        }
        filter.addEventListener("input", render);
        menu.addEventListener("change", () => {
            if (!menu.value) return;
            values[key] = [...(values[key] || []), menu.value];
            filter.value = "";
            render();
            changed();
        });
        render();
        return box;
    }

    function advancedControls(container, original, values, changed) {
        const names = {tag: "標籤", serie: "類型", shelf: "書架", language: "語言", extension: "格式"};
        const controls = original.querySelectorAll("input[name], select[name]");
        for (const field of controls) {
            const key = field.name;
            if (key === "csrf_token") continue;
            const label = field.closest(".form-group, .col-sm-6")?.querySelector("label");
            let title = label?.textContent.trim() || key;
            if (field.multiple) {
                const [action, name] = key.split("_");
                title = (action === "include" ? t("包含", "Include ") : t("排除", "Exclude ")) + t(names[name], name);
                container.append(picker(field, title, values, changed));
                continue;
            }
            const input = field.cloneNode(true);
            for (const attr of ["class", "id", "name", "style"]) input.removeAttribute(attr);
            if (["publishstart", "publishend"].includes(key) || /_(start|end)$/.test(key)) input.type = "date";
            if (key === "ratinghigh" || key === "ratinglow") {
                title = key === "ratinghigh" ? t("最低評分", "Minimum rating") : t("最高評分", "Maximum rating");
                input.step = "0.5";
                input.min = "0";
                input.max = "5";
            }
            input.value = values[key] || "";
            input.addEventListener("input", () => {
                if (input.value.trim()) values[key] = input.value;
                else delete values[key];
                changed();
            });
            const wrap = node("label", title);
            wrap.append(input);
            container.append(wrap);
        }
    }

    let opening = false;
    async function openSmartEditor(item = {}) {
        if (opening || document.getElementById("smart-editor")) return;
        opening = true;
        let dialog;
        try {
            dialog = await fragment(editorURL, "#smart-editor");
        } catch (error) {
            window.alert(unavailable);
            return;
        } finally {
            opening = false;
        }
        document.body.append(dialog);
        const get = (selector) => dialog.querySelector(selector);
        const form = get("form");
        const input = (key) => form.elements.namedItem(key);
        const submit = get("[type=submit]");
        const output = get("output");
        const alert = get("[role=alert]");
        const details = get("details");
        const rules = JSON.parse(JSON.stringify(item.rules || {}));
        let advanced = rules.advanced || {};
        let source = rules.source;
        let controller;
        let timer;
        let saving = false;
        input("name").value = item.name || "";
        input("sort").value = item.sort || "new";
        if (!input("sort").value) input("sort").value = "new";
        input("pinned").checked = item.pinned !== false;
        input("home").checked = Boolean(item.home);
        for (const key of fields) if (input(key)) input(key).value = rules[key] || "";
        for (const key of flags) if (input(key)) input(key).checked = Boolean(rules[key]);
        if (source) {
            get("[data-source]").hidden = false;
            get("[data-source] strong").textContent = item.origin || t("原書架的來源條件", "Existing source");
            if (source.kind.startsWith("personal-")) {
                input("sort").options[0].text = t("最近加入", "Recently added");
                input("sort").options[1].text = t("最早加入", "Oldest added");
            }
        }
        function criteria() {
            const result = {};
            if (source) result.source = source;
            for (const key of fields) if (input(key)?.value) result[key] = input(key).value;
            for (const key of flags) if (input(key)?.checked) result[key] = true;
            if (Object.keys(advanced).some((k) => k !== "shelf_uuids")) result.advanced = advanced;
            return {rules: result, sort: input("sort").value};
        }
        function changed() {
            clearTimeout(timer);
            controller?.abort();
            alert.textContent = "";
            submit.disabled = true;
            get("[data-covers]").replaceChildren();
            const payload = criteria();
            const count = Object.keys(advanced).filter((k) => k !== "shelf_uuids").length;
            get("summary small").textContent = count ? "(" + count + ")" : "";
            if (!Object.keys(payload.rules).length) {
                output.textContent = t("請至少選擇一項條件。", "Select at least one criterion.");
                return;
            }
            output.textContent = t("正在計算符合條件的書籍…", "Finding matches…");
            timer = setTimeout(async () => {
                controller = new AbortController();
                const signal = controller.signal;
                try {
                    const result = await post(dialog.dataset.preview, payload, signal);
                    if (signal.aborted) return;
                    output.textContent = result.count.toLocaleString() + t(" 本 · ", " books · ") + result.summary;
                    for (const url of result.covers) {
                        const image = node("img", "");
                        image.alt = "";
                        image.src = url;
                        get("[data-covers]").append(image);
                    }
                    submit.disabled = saving;
                } catch (error) {
                    if (!signal.aborted) output.textContent = error.message;
                }
            }, 260);
        }
        details.addEventListener("toggle", async () => {
            const container = get("[data-advanced]");
            if (!details.open || container.children.length) return;
            container.textContent = t("載入中…", "Loading…");
            try {
                const original = await fragment(dialog.dataset.form, "form#search");
                if (!dialog.open) return;
                container.replaceChildren();
                advancedControls(container, original, advanced, changed);
            } catch (error) {
                container.textContent = unavailable;
            }
        });
        get("[data-reset]").addEventListener("click", () => {
            advanced = {};
            details.open = false;
            get("[data-advanced]").replaceChildren();
            changed();
        });
        get("[data-remove]").addEventListener("click", () => {
            source = null;
            get("[data-source]").hidden = true;
            input("sort").options[0].text = t("最新入庫", "Newest added");
            input("sort").options[1].text = t("最早入庫", "Oldest added");
            changed();
        });
        form.addEventListener("input", (event) => {
            if ([...fields, ...flags, "sort"].includes(event.target.name)) changed();
            if (event.target === input("name")) alert.textContent = "";
        });
        dialog.querySelectorAll("[data-cancel]").forEach((button) => {
            button.addEventListener("click", () => {
                if (!saving) dialog.close();
            });
        });
        dialog.addEventListener("cancel", (event) => {
            if (saving) event.preventDefault();
        });
        dialog.addEventListener("close", () => {
            clearTimeout(timer);
            controller?.abort();
            dialog.remove();
        });
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (saving || submit.disabled || !input("name").value.trim()) return;
            submit.disabled = saving = true;
            try {
                const result = await post(dialog.dataset.api, {...criteria(), action: "save", kind: "smart",
                    id: item.id, name: input("name").value.trim(), pinned: input("pinned").checked, home: input("home").checked});
                if (document.querySelector("#sc-create")) window.location.reload();
                else window.location.assign(result.url);
            } catch (error) {
                alert.textContent = error.message;
                submit.disabled = saving = false;
            }
        });
        dialog.showModal();
        changed();
    }

    window.SmartShelves = {open: openSmartEditor};
    document.addEventListener("click", (event) => {
        const button = event.target.closest("[data-smart-save], [data-smart-form]");
        if (!button) return;
        if (button.hasAttribute("data-smart-form")) {
            openSmartEditor({rules: {advanced: readAdvanced(button.form)}});
            return;
        }
        const page = button.dataset.smartSave;
        if (page === "search" && button.dataset.searchRules) {
            const rules = JSON.parse(button.dataset.searchRules);
            openSmartEditor({rules, origin: t("書目條件，不含語意延伸結果", "Catalog matches only") + " · " + rules.source.term});
            return;
        }
        const saved = JSON.parse(button.dataset.item);
        if (saved) {
            openSmartEditor(saved);
            return;
        }
        const rules = {advanced: JSON.parse(button.dataset.advanced)};
        if (!["all", "newest", "advsearch"].includes(page)) {
            rules.source = {kind: page};
            if (button.dataset.key && !["personal-favorite", "personal-later", "read", "unread"].includes(page)) {
                rules.source.id = button.dataset.key;
            }
        }
        const filter = document.getElementById("library-filter");
        for (const key of quickKeys) rules[key] = filter.elements.namedItem(key).value;
        openSmartEditor({rules, sort: button.dataset.order, origin: document.querySelector(".library-title h2").textContent});
    });
})();
