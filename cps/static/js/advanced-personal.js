/* eslint-env es2021 */
(function advancedPersonal() {
    "use strict";
    const search = window.advancedSearch;
    if (!search || !search.personal) return;

    const t = (tw, en) => search.tw ? tw : en;
    const strip = document.getElementById("as-presets");
    const tags = new Map(search.tags.map((tag) => [tag.id, tag]));
    const normalize = (str) => str.normalize("NFKC").trim().toLowerCase();
    const collator = new Intl.Collator(search.tw ? "zh-TW" : navigator.language, {numeric: true});
    let active;
    let busy = false;

    function el(tag, css, ...children) {
        const node = document.createElement(tag);
        if (css) node.className = "ap-" + css;
        node.append(...children);
        return node;
    }

    function button(label, handler, css, description) {
        const node = el("button", css, label);
        node.type = "button";
        if (description) {
            node.title = description;
            node.setAttribute("aria-label", description);
        }
        node.addEventListener("click", handler);
        return node;
    }

    function field(label, type = "text") {
        const input = el("input");
        input.type = type;
        input.placeholder = label;
        input.autocomplete = "off";
        input.setAttribute("aria-label", label);
        if (type === "text") {
            input.maxLength = 80;
            input.required = true;
        }
        return input;
    }

    function select(label, options, value) {
        const node = el("select");
        node.setAttribute("aria-label", label);
        options.forEach(([key, title]) => node.add(new Option(title, key)));
        node.value = value;
        return node;
    }

    function check(label, on, handler) {
        const box = el("input");
        box.type = "checkbox";
        box.checked = on;
        box.addEventListener("change", () => handler(box.checked));
        return el("label", "switch", box, label);
    }

    const dialog = el("dialog", "dialog");
    dialog.setAttribute("aria-labelledby", "ap-title");
    const title = el("h1");
    title.id = "ap-title";
    const tools = el("div", "tools");
    const content = el("div", "content");
    const warning = el("div", "error");
    warning.setAttribute("role", "alert");
    const cancel = button(t("取消", "Cancel"), () => dialog.close());
    cancel.autofocus = true;
    dialog.append(el("div", "head", title, tools, cancel), warning, content);
    document.body.append(dialog);
    dialog.addEventListener("cancel", (e) => {
        if (busy) e.preventDefault();
    });

    function panel(name, wide, ...actions) {
        title.textContent = name;
        tools.replaceChildren(...actions);
        dialog.classList.toggle("ap-wide", wide);
        warning.textContent = "";
        content.replaceChildren();
        content.scrollTop = 0;
        if (!dialog.open) dialog.showModal();
        else cancel.focus();
    }

    // Freeze controls while committing, so a late response cannot overwrite another edit.
    async function perform(job) {
        if (busy) return;
        busy = true;
        warning.textContent = "";
        const target = dialog.open ? dialog : strip;
        target.inert = true;
        target.setAttribute("aria-busy", "true");
        try {
            await job();
        } catch (error) {
            if (!dialog.open) panel(t("搜尋組合", "Saved search"), false);
            warning.textContent = error.message;
        } finally {
            target.inert = false;
            target.removeAttribute("aria-busy");
            busy = false;
        }
    }

    function commit(payload, next) {
        return perform(async () => {
            const result = await search.api({...payload, revision: search.personal.revision});
            search.personal = result.personal;
            if (payload.action === "settings") search.refresh();
            renderPresets();
            if (next) next();
            else dialog.close();
        });
    }

    function arrows(label, first, last, move) {
        const up = button("↑", () => move("up"), "icon", t("上移 ", "Move up ") + label);
        const down = button("↓", () => move("down"), "icon", t("下移 ", "Move down ") + label);
        up.disabled = first;
        down.disabled = last;
        return el("div", "tools", up, down);
    }

    function manage(filters) {
        if (busy) return;
        const saved = search.personal;
        const draft = {
            pins: saved.pins.slice(),
            rules: saved.rules.map((r) => ({...r})),
            scope: saved.scope, fold: saved.fold, "clear_missing": false
        };
        const words = field(t("輸入要隱藏的關鍵字", "Keyword to hide"));
        const save = button(t("儲存設定", "Save"), () => {
            if (words.value.trim()) {
                switchTab(true);
                words.focus();
                warning.textContent = t("請先新增或清除尚未加入的關鍵字。", "Add or clear the pending keyword first.");
                return;
            }
            commit({...draft, action: "settings"});
        }, "primary");
        panel(t("管理常用標籤", "Manage tags"), true, save);
        const pinTab = button(t("釘選與排序", "Pinned tags"), () => switchTab(false));
        const ruleTab = button(t("自訂過濾器", "Tag filters"), () => switchTab(true));
        const pinned = el("div", "scroll");
        const catalog = el("div", "scroll");
        const total = el("h2");
        const lookup = field(t("搜尋標籤或分類", "Find tags or groups"), "search");
        const sort = select(t("排序", "Sort"), [
            ["desc", t("書籍數量 ↓", "Book count ↓")],
            ["asc", t("書籍數量 ↑", "Book count ↑")],
            ["name", t("名稱排序", "Name")]
        ], "desc");
        const groups = select(t("分類", "Group"), [["", t("全部分類", "All groups")],
            ...Array.from(new Set(search.tags.map((tag) => tag.group)), (g) => [g, g])], "");
        const clearPins = button(t("清空釘選", "Clear pins"), () => {
            draft.pins = [];
            renderOrder();
            renderCatalog();
        });
        const orderPanel = el("section", "panel", el("div", "options", total, clearPins),
            el("p", "note", t("拖曳或用箭頭調整置頂順序。", "Drag or use the arrows to reorder.")), pinned);
        if (saved.missing) {
            orderPanel.append(check(t("清除已失效的釘選", "Remove unavailable pins") + " (" + saved.missing + ")",
                false, (value) => {
                    draft["clear_missing"] = value;
                }));
        }
        const library = el("section", "panel", el("h2", "", t("標籤庫", "Tags")),
            lookup, el("div", "options", groups, sort), catalog);
        const pinView = el("div", "columns", orderPanel, library);
        const filterView = el("div", "columns");
        content.append(el("div", "tabs", pinTab, ruleTab), pinView, filterView);

        let dragged;
        let maxRows = 80;
        function move(from, to) {
            const [id] = draft.pins.splice(from, 1);
            draft.pins.splice(to, 0, id);
            renderOrder();
            pinned.children[to].scrollIntoView({block: "nearest"});
        }
        function toggle(id) {
            if (draft.pins.includes(id)) draft.pins = draft.pins.filter((x) => x !== id);
            else draft.pins.push(id);
            renderOrder();
            renderCatalog();
            preview();
        }
        function star(tag) {
            const on = draft.pins.includes(tag.id);
            const b = button(on ? "★" : "☆", () => toggle(tag.id), "icon",
                (on ? t("取消釘選 ", "Unpin ") : t("釘選 ", "Pin ")) + tag.name);
            b.setAttribute("aria-pressed", String(on));
            return b;
        }
        function renderOrder() {
            total.textContent = t("已釘選 ", "Pinned ") + draft.pins.length;
            clearPins.disabled = !draft.pins.length;
            const rows = draft.pins.map((id, i) => {
                const name = tags.get(id).name;
                const row = el("div", "row", el("span", "index", String(i + 1)), el("span", "grow", name),
                    arrows(name, !i, i === draft.pins.length - 1, (dir) => move(i, dir === "up" ? i - 1 : i + 1)),
                    button("×", () => toggle(id), "icon", t("移除 ", "Remove ") + name));
                row.draggable = true;
                row.ondragstart = (event) => {
                    dragged = i;
                    event.dataTransfer.setData("text/plain", id);
                };
                row.ondragend = () => {
                    dragged = null;
                };
                row.ondragover = (event) => {
                    if (Number.isInteger(dragged)) event.preventDefault();
                };
                row.ondrop = (event) => {
                    event.preventDefault();
                    if (Number.isInteger(dragged)) move(dragged, i);
                    dragged = null;
                };
                return row;
            });
            pinned.replaceChildren(...rows);
            if (!rows.length) pinned.append(t("從標籤庫點選星號即可釘選。", "Use the star beside a tag to pin it."));
        }
        function renderCatalog() {
            const query = normalize(lookup.value);
            const result = search.tags.filter((tag) => (!groups.value || tag.group === groups.value)
                && normalize(tag.name).includes(query));
            const dir = {desc: -1, name: 0, asc: 1}[sort.value];
            result.sort((a, b) => ((a.count - b.count) * dir) || collator.compare(a.name, b.name));
            const rows = result.slice(0, maxRows).map((tag) => el("div", "row", star(tag),
                el("span", "grow", tag.name), el("span", "note", tag.count.toLocaleString())));
            if (!rows.length) rows.push(t("找不到符合的標籤", "No matching tags"));
            if (result.length > maxRows) {
                rows.push(button(t("顯示更多", "Show more"), () => {
                    maxRows += 80;
                    renderCatalog();
                }));
            }
            catalog.replaceChildren(...rows);
        }
        function resetCatalog() {
            maxRows = 80;
            catalog.scrollTop = 0;
            renderCatalog();
        }
        lookup.oninput = groups.onchange = sort.onchange = resetCatalog;

        const add = el("button", "", t("新增", "Add"));
        add.type = "submit";
        const form = el("form", "options", words, add);
        const scope = select(t("比對範圍", "Match against"), [
            ["name", t("標籤名稱", "Tag names")], ["full", t("名稱與分類", "Names and groups")]
        ], draft.scope);
        const rules = el("div", "rulelist");
        const previewTitle = el("h2");
        const matches = el("div", "scroll");
        const side = el("section", "panel", previewTitle,
            el("p", "note", t("點星號保留個別標籤。", "Pin a tag to keep it visible.")), matches);
        const source = el("section", "panel", el("h2", "", t("隱藏規則", "Hide tags")),
            el("p", "note", t("只隱藏含有任一關鍵字的選項，不會排除書籍。",
                "Hide options containing any keyword. Matching books stay in results.")),
            el("label", "options", t("比對範圍", "Match against"), scope), form, rules,
            check(t("簡繁體一併比對", "Match simplified and traditional Chinese"), draft.fold, (value) => {
                draft.fold = value;
                preview();
            }),
            el("p", "note", t("僅套用於我的帳號，所有裝置共用。", "Applies to your account across devices.")));
        filterView.append(source, side);
        let request = 0;
        let detail = -1;
        function renderRules(counts) {
            rules.replaceChildren(...draft.rules.map((rule, i) => {
                const enabled = check(rule.text, rule.enabled, (value) => {
                    rule.enabled = value;
                    preview();
                });
                const show = button(counts ? String(counts[i].length) + " ›" : "…", () => {
                    detail = detail === i ? -1 : i;
                    matches.scrollTop = 0;
                    preview();
                }, "matches", t("檢視命中項目 ", "Show matches for ") + rule.text);
                show.setAttribute("aria-pressed", String(i === detail));
                return el("div", "row", enabled, show, button("×", () => {
                    draft.rules.splice(i, 1);
                    detail = -1;
                    preview();
                }, "icon", t("移除規則 ", "Remove rule ") + rule.text));
            }));
        }
        async function preview() {
            if (filterView.hidden) return;
            const token = ++request;
            warning.textContent = "";
            previewTitle.textContent = t("比對中…", "Checking…");
            const offset = matches.scrollTop;
            matches.replaceChildren();
            renderRules();
            try {
                const result = await search.api({...draft, action: "preview", revision: saved.revision});
                if (token !== request || !filterView.isConnected || filterView.hidden) return;
                renderRules(result.matches);
                const overview = t("將隱藏 ", "Hidden ") + result.hidden.length;
                previewTitle.replaceChildren(overview);
                if (detail !== -1) {
                    previewTitle.append(button(t("檢視全部", "Show all"), () => {
                        detail = -1;
                        preview();
                    }));
                }
                const ids = detail === -1 ? new Set(result.matches.flat()) : new Set(result.matches[detail]);
                const hidden = new Set(result.hidden);
                for (const id of ids) {
                    const tag = tags.get(id);
                    const state = hidden.has(id) ? t("隱藏", "Hidden") : t("保留", "Visible");
                    matches.append(el("div", "row", star(tag), el("span", "grow", tag.name), el("span", "note", state)));
                }
                if (!ids.size) matches.append(t("目前沒有符合的標籤。", "No matching tags."));
                matches.scrollTop = offset;
            } catch (error) {
                if (token !== request || !filterView.isConnected || filterView.hidden) return;
                warning.textContent = error.message;
                previewTitle.textContent = t("無法預覽", "Preview unavailable");
            }
        }
        scope.onchange = () => {
            draft.scope = scope.value;
            preview();
        };
        form.onsubmit = (event) => {
            event.preventDefault();
            const text = words.value.trim();
            if (!text || draft.rules.some((rule) => normalize(rule.text) === normalize(text))) {
                warning.textContent = t("請輸入新的關鍵字。", "Enter a new keyword.");
                return;
            }
            if (draft.rules.length >= 100) {
                warning.textContent = t("最多 100 條規則。", "Limit of 100 rules reached.");
                return;
            }
            draft.rules.unshift({text, enabled: true});
            words.value = "";
            detail = -1;
            preview();
        };
        function switchTab(useFilters) {
            warning.textContent = "";
            ruleTab.setAttribute("aria-pressed", String(useFilters));
            pinTab.setAttribute("aria-pressed", String(!useFilters));
            pinView.hidden = useFilters;
            filterView.hidden = !useFilters;
            if (useFilters) {
                preview();
            } else {
                renderOrder();
                resetCatalog();
            }
        }
        switchTab(filters);
    }

    function loadPreset(item, run) {
        perform(async () => {
            const result = await search.api({action: "load", id: item.id});
            search.load(result.values);
            active = item.id;
            renderPresets();
            dialog.close();
            if (run) search.form.requestSubmit();
        });
    }

    function editName(item, rename = false) {
        const values = search.values();
        const heading = rename ? t("重新命名", "Rename") :
            (item ? t("更新為目前條件", "Update from current filters") : t("儲存搜尋組合", "Save search"));
        const input = field(t("組合名稱", "Search name"));
        input.value = item ? item.name : "";
        const payload = {action: rename ? "rename" : "save"};
        if (item) payload.id = item.id;
        const submit = el("button", "primary", heading);
        submit.type = "submit";
        const editor = el("form", "editor", el("label", "", t("組合名稱", "Search name"), input));
        if (!rename) {
            payload.values = values;
            payload.pinned = item ? item.pinned : false;
            editor.append(check(t("置頂此搜尋組合", "Pin this search"), payload.pinned, (on) => {
                payload.pinned = on;
            }));
        }
        editor.onsubmit = (event) => {
            event.preventDefault();
            if (submit.disabled || !input.value.trim()) return;
            commit({...payload, name: input.value.trim()});
        };
        panel(heading, false);
        content.append(editor);
        input.focus();
        if (rename) {
            editor.append(submit);
            return;
        }
        submit.disabled = true;
        const summary = el("p", "note", t("正在確認搜尋條件…", "Checking filters…"));
        editor.append(summary, submit);
        search.api({action: "describe", values}).then((result) => {
            if (!editor.isConnected) return;
            summary.textContent = result.summary;
            summary.after(el("strong", "", t("符合書籍 ", "Matching books ") + result.total.toLocaleString()));
            submit.disabled = false;
        }).catch((error) => {
            if (editor.isConnected) summary.textContent = error.message;
        });
    }

    function actions(item) {
        const id = item.id;
        const options = el("div", "menu",
            button(t("載入搜尋條件", "Load filters"), () => loadPreset(item, false)),
            button(t("直接執行搜尋", "Run search"), () => loadPreset(item, true)),
            button(t("更新為目前條件", "Update from current filters"), () => editName(item)),
            button(t("另存目前條件", "Save current filters as new"), () => editName()),
            button(t("重新命名", "Rename"), () => editName(item, true)),
            button(item.pinned ? t("取消置頂", "Unpin") : t("置頂", "Pin"),
                () => commit({action: "pin", id, pinned: !item.pinned})));
        if (window.SmartShelves && search.form.querySelector("[data-smart-form]")) {
            options.append(button(t("建立智慧書架", "Create smart shelf"), () => perform(async () => {
                const result = await search.api({action: "load", id});
                dialog.close();
                window.SmartShelves.open({name: item.name, rules: {advanced: result.values}});
            })));
        }
        options.append(button(t("刪除搜尋組合", "Delete search"), () => {
            panel(t("刪除搜尋組合？", "Delete saved search?"), false);
            content.append(el("p", "", item.name),
                button(t("確認刪除", "Confirm deletion"), () => commit({action: "delete", id}), "danger"));
        }, "danger"));
        panel(item.name, false);
        content.append(options);
    }

    function presetList() {
        panel(t("管理搜尋組合", "Manage searches"), false);
        const items = search.personal.presets;
        items.forEach((item, index) => {
            const first = !index || items[index - 1].pinned !== item.pinned;
            const last = index === items.length - 1 || items[index + 1].pinned !== item.pinned;
            content.append(el("div", "row",
                button((item.pinned ? "★ " : "") + item.name, () => loadPreset(item), "grow"),
                arrows(item.name, first, last, (direction) => commit({action: "move", id: item.id, direction}, presetList)),
                button("•••", () => actions(item), "icon", t("編輯 ", "Edit ") + item.name)));
        });
    }

    function renderPresets() {
        const items = search.personal.presets;
        const head = el("div", "head");
        if (items.length) {
            head.append(el("h2", "", t("我的搜尋組合", "My searches")),
                button(t("管理組合", "Manage"), presetList));
        }
        head.append(button(t("＋ 儲存目前條件", "+ Save current filters"), () => editName(), "save"));
        strip.replaceChildren(head);
        strip.classList.toggle("ap-filled", !!items.length);
        if (!items.length) return;
        const chips = el("div", "chips");
        for (const item of items) {
            const chip = button((item.pinned ? "★ " : "") + item.name, () => loadPreset(item));
            chip.title = item.name;
            chip.setAttribute("aria-pressed", String(active === item.id));
            chips.append(el("div", "chip", chip, button("•••", () => actions(item), "icon",
                t("更多操作 ", "More actions for ") + item.name)));
        }
        strip.append(chips);
    }

    document.getElementById("as-manage").onclick = () => manage(false);
    document.getElementById("as-filter").onclick = () => manage(true);
    search.form.addEventListener("reset", () => {
        active = null;
        renderPresets();
    });
    renderPresets();
})();
