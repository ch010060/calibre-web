/* eslint-env es6 */
/* global getElem, currentImage, readerNavigation, readerSpreads, readerToolbar, toggleReaderControls */
/* exported createPageFavorites */

// Keep the reader's ordinal distinct from the server's natural sort order.
function createPageFavorites(config, entries, slots) {
    "use strict";
    const trigger = getElem("reader-favorite");
    const dialog = getElem("reader-favorite-dialog");
    const choices = getElem("reader-favorite-pair");
    const both = getElem("reader-favorite-both");
    const notice = getElem("reader-favorite-notice");
    const film = getElem("reader-filmstrip");
    const zh = trigger.dataset.zh === "1";
    const byName = new Map();
    const saved = new Map();
    let visible = [];
    let busy = false;
    let ready = false;
    let timer;
    entries.forEach(({name}, index) => {
        if (name) byName.set(name, byName.has(name) ? null : index);
    });

    function update() {
        const pair = visible.length === 2;
        const count = visible.filter((index) => saved.has(index)).length;
        let label = zh ? "收藏此頁" : "Save";
        if (pair) label = zh ? "收藏頁面" : "Save pages";
        else if (count) label = zh ? "已收藏" : "Saved";
        trigger.disabled = busy || !visible.length;
        trigger.title = label + " (M)";
        trigger.lastElementChild.textContent = label;
        trigger.setAttribute("aria-pressed", count === 1 && pair ? "mixed" : String(count > 0));
        trigger.setAttribute("aria-haspopup", pair ? "dialog" : "false");
    }

    function previewStars() {
        for (const tile of film.children) {
            tile.classList.toggle("favorite", saved.has(Number(tile.dataset.tile) - 1));
        }
    }
    new MutationObserver(previewStars).observe(film, {childList: true});

    function apply(data) {
        if (data.revision !== config.revision || !Array.isArray(data.items)) throw new Error("Archive changed");
        const track = getElem("reader-track");
        track.querySelectorAll(".favorite-mark").forEach((el) => el.remove());
        saved.clear();
        for (const item of data.items) {
            // The server-backed fallback alone has no filenames in the client index.
            const index = entries[0].server ? item.page - 1 : byName.get(item.name);
            if (!Number.isInteger(index) || !entries[index]) continue;
            saved.set(index, String(item.id));
            const mark = document.createElement("i");
            mark.className = "favorite-mark";
            mark.style.insetInlineStart = (index / Math.max(1, entries.length - 1) * 100) + "%";
            track.append(mark);
        }
        previewStars();
        ready = true;
        trigger.dispatchEvent(new Event("reader-saved-change"));
    }

    function feedback(text, undo) {
        clearTimeout(timer);
        notice.textContent = text;
        if (undo) {
            const button = document.createElement("button");
            button.type = "button";
            button.textContent = zh ? "復原" : "Undo";
            button.onclick = undo;
            notice.append(button);
        }
        notice.hidden = false;
        timer = setTimeout(() => {
            notice.hidden = true;
        }, 4500);
    }

    function unavailable() {
        const retry = getElem("reader-retry");
        retry.textContent = zh ? "找不到收藏頁面，請返回畫廊或重試" : "Saved page unavailable. Return to gallery or retry.";
        retry.hidden = false;
        toggleReaderControls(true);
    }

    async function request(options) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await fetch(config.url, {...options, signal: controller.signal});
            if (!response.ok || response.redirected) throw new Error("Cannot sync saved pages");
            const data = await response.json();
            apply(data);
            return data.undo;
        } finally {
            clearTimeout(timeout);
        }
    }

    async function load() {
        if (busy) return;
        busy = true;
        update();
        try {
            await request({cache: "no-store"});
        } catch {
            ready = false;
        } finally {
            busy = false;
            update();
        }
    }

    async function change(indices, active, undo = false) {
        if (busy) return;
        if (dialog.open) dialog.close();
        notice.hidden = true;
        busy = true;
        update();
        try {
            const pages = indices.map((index) => {
                const entry = entries[index];
                if (!entry.server && byName.get(entry.name) !== index) throw new Error("Ambiguous page");
                return {name: entry.server ? null : entry.name, page: index + 1};
            });
            const token = await request({
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": document.querySelector("input[name=csrf_token]").value
                },
                body: JSON.stringify(typeof undo === "string" ?
                    {revision: config.revision, undo} : {revision: config.revision, active, pages})
            });
            const numbers = indices.map((i) => i + 1).join(zh ? "、" : ", ");
            const label = zh ? "第 " + numbers + " 頁" : "Page " + numbers;
            const action = active ? (zh ? "已加入收藏" : " saved") : (zh ? "已從收藏移除" : " removed");
            feedback(label + action, undo ? null : () => change(indices, !active, token || true));
        } catch {
            ready = false;
            feedback(zh ? "收藏更新失敗，請重新載入本書。" : "Could not update saved pages. Reload this book.");
        } finally {
            busy = false;
            update();
        }
    }

    function choose() {
        if (trigger.disabled || dialog.open || !visible.includes(currentImage) ||
            getElem("main").inert || getElem("sidebar").classList.contains("open")) return;
        if (!ready) {
            load().then(() => feedback(ready ? (zh ? "已重新載入，請再次選擇" : "Reloaded. Select again.") :
                (zh ? "無法取得收藏，請重新載入本書。" : "Saved pages unavailable. Reload this book.")));
            return;
        }
        if (visible.length === 1) {
            change(visible, !saved.has(visible[0]));
            return;
        }
        // Match the physical positions, including right-to-left spreads. Only
        // build thumbnails when the user opens the picker, never on page turns.
        const pages = visible.slice().sort((a, b) =>
            slots[a].getBoundingClientRect().left - slots[b].getBoundingClientRect().left);
        choices.replaceChildren();
        for (const index of pages) {
            const selected = saved.has(index);
            const button = document.createElement("button");
            button.type = "button";
            button.dataset.page = index + 1;
            button.setAttribute("aria-pressed", String(selected));
            const canvas = document.createElement("canvas");
            const source = slots[index];
            const ratio = Math.min(280 / source.width, 400 / source.height);
            canvas.width = Math.max(1, Math.round(source.width * ratio));
            canvas.height = Math.max(1, Math.round(source.height * ratio));
            const context = canvas.getContext("2d");
            if (context) context.drawImage(source, 0, 0, canvas.width, canvas.height);
            const label = document.createElement("span");
            label.append(trigger.firstElementChild.cloneNode(true), zh ? "第 " + (index + 1) + " 頁" : "Page " + (index + 1));
            button.append(canvas, label);
            button.onclick = () => change([index], !selected);
            choices.append(button);
        }
        const missing = pages.filter((i) => !saved.has(i));
        both.textContent = missing.length ? (zh ? "兩頁都收藏" : "Save both") : (zh ? "移除兩頁" : "Remove both");
        both.onclick = () => change(missing.length ? missing : pages, !!missing.length);
        dialog.showModal();
    }

    trigger.addEventListener("click", choose);
    getElem("reader-favorite-close").onclick = () => dialog.close();
    dialog.addEventListener("close", () => {
        choices.replaceChildren();
        toggleReaderControls(true);
    });
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden && !dialog.open) load();
    });

    function handleKey(event) {
        if (dialog.open) return true;
        if (event.key !== "m" && event.key !== "M") return false;
        if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing ||
            readerSpreads.active() || readerToolbar.active() || readerNavigation.active() ||
            event.target.closest("input, textarea, select, [contenteditable], #settings-modal")) return false;
        if (!event.repeat) choose();
        event.preventDefault();
        return true;
    }

    return {
        load, handleKey, unavailable,
        pages: () => Array.from(saved.keys(), (i) => i + 1).sort((a, b) => a - b),
        find(id) {
            for (const [index, key] of saved) if (key === id) return index;
        },
        commit(displayed) {
            visible = displayed;
            update();
        }
    };
}
