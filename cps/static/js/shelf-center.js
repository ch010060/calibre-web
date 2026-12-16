(function () {
    "use strict";
    const root = document.getElementById("shelf-center");
    const {payload, words} = JSON.parse(root.querySelector("#sc-state").textContent);
    const grid = root.querySelector(".sc-grid");
    const picker = root.querySelector("#sc-picker");
    const actions = root.querySelector("#sc-actions");
    const editor = root.querySelector("#sc-editor");
    const field = editor.querySelector("input");
    const submit = editor.querySelector("[type=submit]");
    let current;
    let busy = false;

    async function post(url, data) {
        const response = await fetch(url, {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf},
            body: JSON.stringify(data)
        });
        if (response.status === 409) throw new Error(words.conflict);
        if (!response.ok || response.redirected) throw new Error(words.error);
        return response.json();
    }

    // Do not run a saved query for every shelf when opening the center.
    const queue = new Set();
    let pending = 0;
    let previewGeneration = 0;
    const previews = new IntersectionObserver((changes) => {
        for (const change of changes) {
            if (change.isIntersecting) queue.add(change.target);
            else queue.delete(change.target);
        }
        startNext();
    }, {rootMargin: "80px"});
    function startNext() {
        while (pending < 2 && queue.size) {
            const card = queue.values().next().value;
            queue.delete(card);
            if (card.hidden) continue;
            previews.unobserve(card);
            pending++;
            requestPreview(card);
        }
    }
    async function requestPreview(card) {
        const generation = previewGeneration;
        const {kind, id} = payload.items[card.dataset.index];
        const count = card.querySelector(".sc-count");
        const stack = card.querySelector(".sc-stack");
        try {
            const data = await post(payload.preview, {kind, id});
            if (generation !== previewGeneration) return;
            const label = words.count.replace("{n}", data.count);
            if (count.textContent !== label) count.textContent = label;
            const covers = data.covers.slice(0, 4);
            const images = stack.querySelectorAll("img");
            if (images.length === covers.length &&
                covers.every((url, i) => images[i].getAttribute("src") === url)) return;
            stack.querySelector("svg").style.display = covers.length ? "none" : "";
            for (const [i, url] of covers.entries()) {
                const image = images[i] || document.createElement("img");
                if (!images[i]) {
                    image.alt = "";
                    image.decoding = "async";
                    stack.append(image);
                }
                if (image.getAttribute("src") !== url) image.src = url;
            }
            for (let i = covers.length; i < images.length; i++) images[i].remove();
        } catch (error) {
            if (generation !== previewGeneration) return;
            count.textContent = words.missing;
            stack.querySelectorAll("img").forEach((image) => image.remove());
            stack.querySelector("svg").style.display = "";
        } finally {
            pending--;
            startNext();
        }
    }

    function setFilter(kind) {
        for (const button of root.querySelectorAll("[data-show]")) {
            button.setAttribute("aria-pressed", button.dataset.show === kind);
        }
        for (const card of grid.children) card.hidden = kind !== "all" && kind !== card.dataset.kind;
        root.querySelector("#sc-empty").hidden = !!grid.querySelector("article:not([hidden])");
    }
    for (const button of root.querySelectorAll("[data-show]")) {
        button.addEventListener("click", () => setFilter(button.dataset.show));
    }

    function refreshState() {
        const item = payload.items[current.dataset.index];
        current.querySelector("[data-pin]").setAttribute("aria-pressed", item.pinned);
        current.querySelector(".sc-home").hidden = !item.home;
        actions.querySelector("#sc-title").textContent = item.name;
        actions.querySelector("[data-op=edit]").hidden = item.kind !== "smart";
        actions.querySelector("[data-op=pin]").setAttribute("aria-pressed", item.pinned);
        actions.querySelector("[data-op=home]").setAttribute("aria-pressed", item.home);
        actions.querySelector("[data-op=up]").disabled = !current.previousElementSibling;
        actions.querySelector("[data-op=down]").disabled = !current.nextElementSibling;
    }

    function showActions(card) {
        if (busy || actions.open) return;
        current = card;
        refreshState();
        actions.querySelector("[role=alert]").hidden = true;
        actions.showModal();
    }

    function showEditor(action, item) {
        const deleting = action === "delete";
        actions.close();
        editor.dataset.action = action;
        editor.querySelector("[role=alert]").hidden = true;
        editor.querySelector("#sc-editor-title").textContent = words[action] + " · " + item.name;
        editor.querySelector("#sc-warning").hidden = !deleting;
        field.parentElement.hidden = field.disabled = deleting;
        field.value = item.name;
        if (action === "duplicate") {
            const suffix = " " + words.copy;
            const limit = field.maxLength - suffix.length;
            // Do not leave half a surrogate pair when truncating a long name.
            const name = item.name.slice(0, limit).replace(/[\uD800-\uDBFF]$/, "");
            field.value = name.trimEnd() + suffix;
        }
        submit.textContent = deleting ? words.delete : words.save;
        editor.showModal();
        if (!deleting) field.select();
    }

    async function update(data) {
        if (busy) return;
        const item = payload.items[current.dataset.index];
        const {action} = data;
        const dialog = root.querySelector("dialog[open]");
        const alert = (dialog || root).querySelector("[role=alert]");
        alert.hidden = true;
        if (action === "pin") data.active = !item.pinned;
        if (action === "home") data.active = !item.home;
        busy = true;
        root.setAttribute("aria-busy", "true");
        try {
            const response = await post(payload.api, {...data, kind: item.kind, id: item.id});
            if (!response.ok) throw new Error(words.error);
            if (action === "pin") {
                item.pinned = data.active;
            } else if (action === "home") {
                item.home = data.active;
            } else if (action === "up" || action === "down") {
                // Ordering is shared by both types, including hidden cards.
                setFilter("all");
                if (action === "up") grid.insertBefore(current, current.previousElementSibling);
                else grid.insertBefore(current.nextElementSibling, current);
                current.scrollIntoView({block: "nearest"});
            } else {
                window.location.reload();
                return;
            }
            refreshState();
            if (window.PersonalShelves) window.PersonalShelves.refresh();
        } catch (error) {
            const message = dialog && !dialog.open ? root.querySelector("[role=alert]") : alert;
            message.textContent = error.message === words.conflict ? words.conflict : words.error;
            message.hidden = false;
        } finally {
            busy = false;
            root.removeAttribute("aria-busy");
        }
    }

    function bindCard(card) {
        previews.observe(card);
        card.querySelector("[data-manage]").addEventListener("click", () => showActions(card));
        card.querySelector("[data-pin]").addEventListener("click", () => {
            if (busy) return;
            current = card;
            update({action: "pin"});
        });
        const link = card.querySelector(".sc-link");
        link.addEventListener("contextmenu", (event) => {
            event.preventDefault();
            showActions(card);
        });
        let timer;
        let held = false;
        let start;
        link.addEventListener("pointerdown", (event) => {
            held = false;
            clearTimeout(timer);
            if (event.pointerType !== "touch" || !event.isPrimary) return;
            start = event;
            timer = setTimeout(() => {
                held = true;
                showActions(card);
            }, 500);
        });
        function cancelPress() {
            clearTimeout(timer);
            start = null;
        }
        for (const type of ["pointerup", "pointercancel", "pointerleave"]) {
            link.addEventListener(type, cancelPress);
        }
        link.addEventListener("pointermove", (event) => {
            if (start && Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY) > 8) cancelPress();
        });
        link.addEventListener("click", (event) => {
            if (held) event.preventDefault();
            held = false;
        });
    }
    for (const card of grid.children) bindCard(card);

    actions.addEventListener("click", (event) => {
        const action = event.target.closest("[data-op]")?.dataset.op;
        if (!action || busy) return;
        const item = payload.items[current.dataset.index];
        if (action === "edit") {
            actions.close();
            window.SmartShelves.open(item);
        } else if (["duplicate", "rename", "delete"].includes(action)) {
            showEditor(action, item);
        } else {
            update({action});
        }
    });
    editor.querySelector("form").addEventListener("submit", (event) => {
        event.preventDefault();
        const action = editor.dataset.action;
        update(action === "delete" ? {action} : {action, name: field.value.trim()});
    });
    for (const close of root.querySelectorAll("[data-close]")) {
        close.addEventListener("click", () => close.closest("dialog").close());
    }
    root.querySelector("#sc-create").addEventListener("click", () => picker.showModal());
    root.querySelector("#sc-new-smart").addEventListener("click", () => {
        picker.close();
        window.SmartShelves.open();
    });
    const url = new URL(window.location.href);
    if (url.searchParams.get("new") === "1") {
        url.searchParams.delete("new");
        window.history.replaceState(window.history.state, "", url);
        picker.showModal();
    }
    let validation;
    window.addEventListener("pagehide", () => validation?.abort());
    window.addEventListener("pageshow", async (event) => {
        if (!event.persisted) return;
        validation?.abort();
        validation = new AbortController();
        const {signal} = validation;
        try {
            const response = await fetch(location.href, {cache: "no-store", signal});
            if (!response.ok || response.redirected) throw new Error();
            const fragment = document.createElement("template");
            fragment.innerHTML = await response.text();
            if (signal.aborted) return;
            const fresh = fragment.content.querySelector("#shelf-center");
            if (!fresh || !fresh.dataset.owner || fresh.dataset.owner !== root.dataset.owner) throw new Error();
            const next = JSON.parse(fresh.querySelector("#sc-state").textContent);
            root.dataset.csrf = fresh.dataset.csrf;
            window.PersonalShelves?.refreshTokens?.(fragment.content);
            // Manual moves reorder the cards without changing their payload indices.
            const items = Array.from(grid.children, (card) => payload.items[card.dataset.index]);
            if (JSON.stringify(next.payload.items) !== JSON.stringify(items) ||
                JSON.stringify(next.words) !== JSON.stringify(words)) {
                const draft = document.querySelector("#sc-editor[open], #smart-editor[open]");
                if (draft) {
                    draft.addEventListener("close", () => {
                        if (!signal.aborted) location.reload();
                    }, {once: true});
                } else {
                    location.reload();
                }
                return;
            }
            // Shelf membership can change independently from the shelf settings.
            previewGeneration++;
            queue.clear();
            previews.disconnect();
            for (const card of grid.children) previews.observe(card);
        } catch {
            if (!signal.aborted) location.reload();
        }
    });
}());
