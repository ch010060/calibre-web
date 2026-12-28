/* Shared account-scoped actions for book cards, tables, galleries and the reader. */
(function () {
    "use strict";
    const api = document.querySelector("meta[name=personal-shelves-url]");
    if (!api || window.PersonalShelves) return;
    const zh = api.dataset.zh === "1";
    const kinds = {
        favorite: {
            path: "M12 21 3.8 13C-2 6.4 6.5-.5 12 5.8 17.5-.5 26 6.4 20.2 13Z",
            title: zh ? "我的最愛" : "Favorites",
            labels: zh ? ["收藏", "已收藏"] : ["Favorite", "Favorited"]
        },
        later: {
            path: "M6 3h12v18l-6-4-6 4z",
            title: zh ? "想讀" : "Want to read",
            labels: zh ? ["想讀", "已加入想讀"] : ["Read later", "Saved for later"]
        }
    };
    const pending = new Map();
    let queue = Promise.resolve();
    let state = null;
    let membership;
    let hideTimer;
    const notice = document.createElement("div");
    notice.className = "ps-notice";
    notice.setAttribute("role", "status");
    notice.hidden = true;
    document.body.append(notice);

    function toast(text, undo) {
        clearTimeout(hideTimer);
        // Keep feedback inside the active top layer, including reader fullscreen.
        const container = document.querySelector("dialog[open]") || document.fullscreenElement || document.body;
        container.append(notice);
        notice.textContent = text;
        if (undo) {
            const control = document.createElement("button");
            control.type = "button";
            control.textContent = zh ? "復原" : "Undo";
            control.addEventListener("click", () => {
                notice.hidden = true;
                undo();
            }, {once: true});
            notice.append(control);
        }
        notice.hidden = false;
        hideTimer = setTimeout(() => {
            notice.hidden = true;
        }, 4000);
    }

    function paint(el) {
        const kind = el.dataset.personalKind;
        const id = Number(el.dataset.personalBook);
        const active = membership?.[kind].has(id) || false;
        el.disabled = !state || pending.has(kind + id);
        el.setAttribute("aria-pressed", String(active));
        el.title = (active ? (zh ? "移出" : "Remove from ") : (zh ? "加入" : "Add to ")) + kinds[kind].title;
        const label = el.querySelector(".ps-label");
        if (label) label.textContent = kinds[kind].labels[Number(active)];
    }

    function button(id, kind, withLabel = false) {
        const el = document.createElement("button");
        el.type = "button";
        el.className = "ps-toggle";
        el.dataset.personalKind = kind;
        el.dataset.personalBook = id;
        el.setAttribute("aria-label", kinds[kind].title);
        el.innerHTML = "<svg viewBox=\"0 0 24 24\" aria-hidden=\"true\"><path d=\"" + kinds[kind].path + "\"/></svg>";
        if (withLabel) {
            const label = document.createElement("span");
            label.className = "ps-label";
            el.append(label);
        }
        paint(el);
        return el;
    }

    function customSelect(id) {
        const select = document.getElementById("ps-custom")?.content.firstElementChild.cloneNode(true);
        if (!select) return document.createDocumentFragment();
        select.addEventListener("change", async () => {
            const option = select.selectedOptions[0];
            select.disabled = true;
            try {
                if (!state?.custom.some((item) => item.id === Number(option.dataset.shelf))) {
                    throw new Error("Shelf unavailable");
                }
                const url = option.value.replace(/\/0$/, "/" + id);
                const response = await fetch(url, {method: "POST", headers: {
                    "X-Requested-With": "XMLHttpRequest", "X-CSRFToken": api.dataset.csrf
                }});
                if (response.status !== 204 || response.redirected) throw new Error("Shelf not updated");
                toast((zh ? "已加入" : "Added to ") + option.textContent);
                option.disabled = true;
                await refresh();
            } catch {
                toast(zh ? "無法加入，請確認書架或書籍是否已在其中。" : "Unable to add. Check for an existing entry.");
            } finally {
                select.selectedIndex = 0;
                select.disabled = false;
            }
        });
        return select;
    }

    function mount(root) {
        root.querySelectorAll("[data-ps-pair]:empty").forEach((slot) => {
            const label = slot.classList.contains("ps-gallery");
            slot.append(button(slot.dataset.psPair, "favorite", label), button(slot.dataset.psPair, "later", label));
        });
    }

    function paintAll() {
        document.querySelectorAll("button[data-personal-kind][data-personal-book]").forEach(paint);
    }

    // Serialize state snapshots so an earlier GET can never overwrite a newer write.
    function request(change) {
        const result = queue.then(async () => {
            const headers = change ? {"Content-Type": "application/json", "X-CSRFToken": api.dataset.csrf} : {};
            if (api.dataset.account) headers["X-Library-Account"] = api.dataset.account;
            const response = await fetch(api.content, {
                cache: "no-store",
                method: change ? "POST" : "GET",
                headers,
                body: change ? JSON.stringify(change) : null
            });
            if (!response.ok || response.redirected) throw new Error("Personal shelves unavailable");
            const data = await response.json();
            if (!Array.isArray(data.favorite) || !Array.isArray(data.later)) throw new Error("Invalid shelf state");
            state = data;
            membership = {favorite: new Set(data.favorite), later: new Set(data.later)};
            paintAll();
            document.dispatchEvent(new CustomEvent("personal-shelves", {detail: data}));
            return data;
        });
        queue = result.catch(() => {});
        return result;
    }

    function refresh() {
        return request().catch(() => {
            state = membership = null;
            paintAll();
        });
    }

    function set(id, kind, active, undo = false) {
        const key = kind + id;
        if (pending.has(key)) return pending.get(key);
        const change = {id, kind, active};
        const result = request(change).then((data) => {
            document.dispatchEvent(new CustomEvent("personal-shelves-changed", {detail: change}));
            const verb = active ? (zh ? "已加入" : "Added to ") : (zh ? "已移出" : "Removed from ");
            toast(verb + kinds[kind].title, undo ? null : () => set(id, kind, !active, true));
            return data;
        }).catch(() => {
            toast(zh ? "書架更新失敗，請確認後再試。" : "Unable to update shelves. Check and try again.");
            return refresh();
        }).finally(() => {
            pending.delete(key);
            paintAll();
        });
        pending.set(key, result);
        paintAll();
        return result;
    }

    document.addEventListener("click", (event) => {
        const el = event.target.closest("button[data-personal-kind][data-personal-book]");
        if (!el || el.disabled || !state || event.defaultPrevented) return;
        const id = Number(el.dataset.personalBook);
        const kind = el.dataset.personalKind;
        el.closest("#library-preview")?.close();
        set(id, kind, !membership[kind].has(id));
    });
    if (window.jQuery) {
        $(document).ajaxSuccess((event, xhr, options) => {
            // Manual completion and the final spread can both remove a saved book.
            if (options.url === document.getElementById("have_read_form")?.action ||
                (options.url === window.calibre?.bookmarkUrl && /(?:^|&)finished=1(?:&|$)/.test(options.data))) {
                refresh();
            }
        });
    }
    // Coalesce paired BFCache events only. Writes and explicit refreshes keep their queue order.
    let restoreFrame;
    function scheduleRefresh() {
        cancelAnimationFrame(restoreFrame);
        if (!document.hidden) restoreFrame = requestAnimationFrame(refresh);
    }
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) scheduleRefresh();
    });
    document.addEventListener("visibilitychange", scheduleRefresh);
    // Call only after validating the refreshed document belongs to this account.
    function refreshTokens(fragment) {
        const token = fragment.querySelector("meta[name=personal-shelves-url]")?.dataset.csrf;
        if (!token) return;
        api.dataset.csrf = token;
        const editor = document.getElementById("cover-editor");
        if (editor) editor.dataset.token = token;
        document.querySelectorAll("input[type=hidden][name=csrf_token]").forEach((input) => {
            input.value = token;
        });
    }
    window.PersonalShelves = {get: () => state, button, customSelect, mount, set, refresh, refreshTokens};
    mount(document);
    refresh();
}());
