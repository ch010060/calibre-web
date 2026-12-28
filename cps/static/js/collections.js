/* Collection-only controls. Never start a reader, fetch an archive or warm a page here. */
(function () {
    "use strict";
    const root = document.getElementById("collections");
    const text = JSON.parse(document.getElementById("co-words").textContent);
    const toast = document.getElementById("co-toast");
    const find = (sel) => root.querySelector(sel);
    const all = (sel) => Array.from(root.querySelectorAll(sel));
    const account = Number(root.dataset.account);
    const kind = root.dataset.tab;
    let stream;
    const selected = () => all("[data-pick]:checked").map((box) => Number(box.closest("article").dataset.id));
    let pending = false;
    let drag;
    let timer;
    let targets;

    function notice(message, token) {
        clearTimeout(timer);
        toast.textContent = message;
        if (token) {
            const control = document.createElement("button");
            control.type = "button";
            control.textContent = text.undo;
            control.onclick = () => change("restore", [], null, token);
            toast.append(control);
        }
        toast.hidden = false;
        timer = setTimeout(() => {
            toast.hidden = true;
        }, 6500);
    }

    async function post(url, body) {
        const response = await fetch(url, {
            method: "POST", redirect: "error", cache: "no-store",
            headers: {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf},
            body: JSON.stringify({...body, account})
        });
        if (!response.ok) throw Error(String(response.status));
        return response.json();
    }

    function startStream() {
        const grid = find(".co-cards, .co-lines");
        const pane = root.closest(".col-sm-10");
        const pager = find(".co-pager");
        if (!pager || !pane || !window.bookStream || root.classList.contains("co-selecting")) return;
        const content = find(".co-content");
        function describe(section, nav, url) {
            return {number: Number(nav.dataset.page), size: Number(nav.dataset.size), total: Number(nav.dataset.total),
                url, prev: nav.querySelector("[data-prev]")?.getAttribute("href"),
                next: nav.querySelector("[data-next]")?.getAttribute("href"), nav: nav.cloneNode(true),
                order: section.dataset.readingOrder, more: section.querySelector(":scope > a[rel=next]")?.cloneNode(true),
                primary: section.querySelector(".co-tools .co-primary")?.getAttribute("href")};
        }
        async function load(url, signal) {
            const response = await fetch(url, {signal, priority: "low", cache: "no-store", redirect: "error",
                headers: {"X-Library-Prefetch": "page"}});
            if (!response.ok) return;
            const template = document.createElement("template");
            template.innerHTML = await response.text();
            const next = template.content.getElementById("collections");
            const nav = next?.querySelector(".co-pager");
            if (!nav || next.dataset.account !== root.dataset.account || next.dataset.tab !== kind ||
                next.dataset.version !== root.dataset.version) return;
            const page = describe(next.querySelector(".co-content"), nav, url);
            page.cards = Array.from(next.querySelector(".co-cards, .co-lines").children);
            return page;
        }
        function activate(page) {
            content.dataset.readingOrder = page.order;
            content.querySelector(":scope > a[rel=next]")?.remove();
            if (page.more) content.append(page.more);
            const primary = find(".co-tools .co-primary");
            if (primary) {
                primary.hidden = !page.primary;
                if (page.primary) primary.href = page.primary;
            }
            pager.dataset.page = page.number;
            pager.replaceChildren(...page.nav.cloneNode(true).childNodes);
        }
        stream = window.bookStream({grid, pane, account, initial: describe(content, pager, location.href),
            load, activate, onExtend: window.resetJackets});
    }
    startStream();
    window.addEventListener("library-continuous", () => {
        stream?.dispose(true);
        stream = null;
        startStream();
    });

    async function refresh(syncSidebar = true) {
        const saved = stream?.anchor();
        stream?.dispose(true);
        stream = null;
        const response = await fetch(location.href, {cache: "no-store", redirect: "error"});
        if (!response.ok) throw Error();
        const doc = new DOMParser().parseFromString(await response.text(), "text/html");
        const updated = doc.getElementById("collections");
        if (!updated || updated.dataset.account !== root.dataset.account || updated.dataset.tab !== kind) {
            location.reload();
            return;
        }
        root.dataset.version = updated.dataset.version;
        root.dataset.csrf = updated.dataset.csrf;
        root.classList.remove("co-selecting");
        root.replaceChildren(...updated.children);
        window.resetJackets();
        startStream();
        stream?.restore(saved);
        window.PersonalShelves?.refreshTokens(doc);
        if (syncSidebar) await window.PersonalShelves?.refresh();
    }

    async function change(action, ids, target, token) {
        if (pending) return;
        pending = true;
        root.setAttribute("aria-busy", "true");
        try {
            const result = await post(root.dataset.api, {kind, action, ids, target, token, version: root.dataset.version});
            await refresh();
            const key = action === "remove" ? "removed" : action === "restore" ? "restored" : "changed";
            notice(text[key], result.undo);
            if (ids.length === 1 && (action === "move" || action === "pin")) {
                find("article[data-id=\"" + ids[0] + "\"] button[data-op=\"pin\"]")?.focus();
            }
        } catch (error) {
            if (error.message === "409") {
                notice(text.conflict);
                await refresh().catch(() => notice(text.error));
            } else {
                notice(text.error);
            }
        } finally {
            root.removeAttribute("aria-busy");
            pending = false;
        }
    }

    function batchCount() {
        const count = selected().length;
        find(".co-batch span").textContent = count + " " + text.books;
        for (const button of all(".co-batch button")) button.disabled = !count;
    }

    function toggleBatch(button) {
        const active = button.getAttribute("aria-pressed") !== "true";
        button.setAttribute("aria-pressed", String(active));
        button.querySelector("span").textContent = active ? text.finish : text.select;
        find(".co-batch").hidden = !active;
        root.classList.toggle("co-selecting", active);
        if (active) {
            stream?.dispose(true);
            stream = null;
        } else {
            startStream();
        }
        for (const box of all("[data-pick]")) {
            box.hidden = !active;
            box.checked = false;
        }
        batchCount();
    }

    function drawGroups(shelves) {
        const list = find(".co-groups");
        list.replaceChildren();
        for (const shelf of shelves) {
            const row = document.createElement("label");
            const count = document.createElement("small");
            const input = document.createElement("input");
            input.type = "checkbox";
            input.value = shelf.id;
            input.checked = shelf.selected === targets.length;
            input.indeterminate = shelf.selected > 0 && !input.checked;
            count.textContent = shelf.count + " " + text.books;
            row.append(document.createTextNode(shelf.name), count, input);
            list.append(row);
        }
    }

    async function organize(ids) {
        if (!ids.length || pending) return;
        targets = ids;
        pending = true;
        try {
            const result = await post(root.dataset.groups, {action: "list", ids});
            const selectedBooks = find(".co-selected");
            selectedBooks.textContent = ids.length + " " + text.books;
            if (ids.length === 1) {
                const row = find("article[data-id=\"" + ids[0] + "\"]");
                selectedBooks.replaceChildren(row.querySelector("img").cloneNode(), row.querySelector(".co-info").cloneNode(true));
            }
            const later = find(".co-later input");
            const state = window.PersonalShelves?.get();
            const count = ids.filter((id) => state?.later.includes(id)).length;
            later.disabled = !state;
            later.indeterminate = !!count && count < ids.length;
            later.checked = count === ids.length;
            later.removeAttribute("data-edited");
            find("form").reset();
            find("dialog p").textContent = "";
            drawGroups(result.shelves);
            find("dialog").showModal();
        } catch {
            notice(text.error);
        } finally {
            pending = false;
        }
    }

    async function save(create) {
        if (pending) return;
        const dialog = find("dialog");
        const form = find("form");
        const changed = all(".co-groups input[data-edited]");
        const changes = (checked) => changed.filter((el) => el.checked === checked).map((el) => Number(el.value));
        const later = find(".co-later input");
        const body = create ? {action: "create", ids: [], name: form.querySelector("input").value.trim()} :
            {action: "update", ids: targets, add: changes(true), remove: changes(false)};
        if (!create && later.hasAttribute("data-edited")) body.later = later.checked;
        pending = true;
        const error = find("dialog p");
        error.textContent = "";
        try {
            const result = await post(root.dataset.groups, body);
            if (create) {
                // Creating a shelf commits only its name. Keep draft checkboxes until Save.
                const edits = new Map(changed.map((el) => [Number(el.value), el.checked]));
                const previous = new Map(all(".co-groups input").map((el) => [Number(el.value),
                    el.indeterminate ? 1 : el.checked ? targets.length : 0]));
                drawGroups(result.shelves.map((s) => ({...s, selected: previous.get(s.id) || 0})));
                edits.set(result.created, true);
                for (const el of all(".co-groups input")) {
                    if (!edits.has(Number(el.value))) continue;
                    el.checked = edits.get(Number(el.value));
                    el.indeterminate = false;
                    el.dataset.edited = "1";
                }
                form.reset();
                find(".co-groups input[value=\"" + result.created + "\"]").focus();
            } else {
                dialog.close();
                await refresh();
                notice(text.saved);
            }
        } catch (err) {
            if (dialog.open) error.textContent = create && err.message === "409" ? text.duplicate : text.error;
            else notice(text.error);
        } finally {
            pending = false;
        }
    }

    root.addEventListener("submit", (event) => {
        event.preventDefault();
        save(true);
    });
    root.addEventListener("change", (event) => {
        const input = event.target;
        if (input.matches("[data-sort]")) location.assign(input.value);
        if (input.matches("[data-pick]")) batchCount();
        if (input.matches("dialog input[type=\"checkbox\"]")) input.dataset.edited = "1";
    });
    root.addEventListener("click", (event) => {
        const row = event.target.closest("article[data-id]");
        if (row && root.classList.contains("co-selecting") && !event.target.matches("[data-pick]")) {
            event.preventDefault();
            row.querySelector("[data-pick]").click();
            return;
        }
        const button = event.target.closest("[data-op]");
        if (!button || pending) return;
        const ids = row ? [Number(row.dataset.id)] : selected();
        switch (button.dataset.op) {
            case "batch": toggleBatch(button); break;
            case "group": organize(ids); break;
            case "save": save(false); break;
            case "close": find("dialog").close(); break;
            default: change(button.dataset.op, ids, Number(button.dataset.target)); break;
        }
    });
    root.addEventListener("dragstart", (event) => {
        drag = event.target.closest("article[draggable]");
        if (!drag || root.classList.contains("co-selecting")) {
            event.preventDefault();
            return;
        }
        event.dataTransfer.setData("text/plain", drag.dataset.id);
        event.dataTransfer.effectAllowed = "move";
    });
    root.addEventListener("dragover", (event) => {
        if (drag && event.target.closest("article[draggable]")) event.preventDefault();
    });
    root.addEventListener("dragend", () => {
        drag = null;
    });
    root.addEventListener("drop", (event) => {
        event.preventDefault();
        const row = event.target.closest("article[draggable]");
        if (drag && row && row !== drag && row.className === drag.className) {
            change("move", [Number(drag.dataset.id)], Number(row.dataset.id));
        }
    });
    // Reconcile on return, never while another tab's user is editing a draft here.
    function reconcile(syncSidebar) {
        if (pending || history.state?.comicImmersive || find("dialog").open || root.classList.contains("co-selecting")) return;
        pending = true;
        refresh(syncSidebar).catch(() => notice(text.error)).finally(() => {
            pending = false;
        });
    }
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) reconcile();
    });
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) reconcile();
    });
    window.addEventListener("calibre-comic-return", () => reconcile(false));
}());
