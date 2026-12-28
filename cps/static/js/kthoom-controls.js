/* eslint-env es6 */
/* global getElem, readerNavigation, pageFavorites, pageQueue, settings, savedPage,
          totalImages, getSpreadIndices, toggleReaderControls */
/* exported createReaderControls */

function createReaderControls() {
    "use strict";
    const dialog = getElem("reader-sheet");
    const actions = getElem("reader-actions");
    const more = getElem("reader-more");
    const zh = dialog.dataset.zh === "1";
    const device = window.readerDevice;
    const tiles = getElem("jump-tiles");
    const input = getElem("jump-number");
    const saved = getElem("jump-saved");
    const zones = getElem("gesture-zones");
    let favorites = [];
    let filtered = false;
    let first = 0;
    const size = 10;

    function sync() {
        const prefs = device.read();
        getElem("reader-navigation").classList.toggle("compact", prefs.dense);
        if (!prefs.dense) more.setAttribute("aria-expanded", "false");
        if (!dialog.open) return;
        getElem("gesture-scope").hidden = !device.canSync;
        getElem("scope-hint").textContent = prefs.scope === "device" ?
            (zh ? "只在此裝置覆寫下方偏好。" : "Changes below stay on this device.") :
            (zh ? "同步下方偏好，保留各裝置的覆寫。" : "Sync these preferences, keeping local overrides.");
        for (const button of dialog.querySelectorAll("[data-pref]")) {
            const value = prefs[button.dataset.pref];
            if (typeof value === "boolean") {
                button.setAttribute("aria-checked", String(value));
                button.textContent = value ? (zh ? "開啟" : "On") : (zh ? "關閉" : "Off");
            } else {
                button.setAttribute("aria-pressed", String(value === button.value));
            }
        }
        const hints = {
            standard: zh ? "輕點兩側翻頁，點中央顯示工具列。" : "Tap the sides to turn and the center for controls.",
            turn: zh ? "擴大兩側翻頁區，中央保留 14% 顯示工具列。" : "Wider turn zones with a 14% center strip.",
            onehand: zh ? "下方四分之一擴大翻頁區，方便拇指操作。" : "Wider thumb zones in the bottom quarter."
        };
        getElem("gesture-hint").textContent = getElem("profile-hint").textContent = hints[prefs.profile];
        getElem("gesture-hold").textContent = prefs.lens ?
            (zh ? "暫時放大，放開還原" : "Magnify until released") : (zh ? "已關閉" : "Off");
        const reverse = !!settings.direction !== (settings.pageDisplay !== 1 && settings.rotateTimes >= 2);
        const previous = zh ? "上一頁" : "Previous";
        const next = zh ? "下一頁" : "Next";
        zones.firstElementChild.textContent = reverse ? next : previous;
        zones.lastElementChild.textContent = reverse ? previous : next;
        zones.classList.toggle("vertical", settings.pageDisplay !== 1 && !!(settings.rotateTimes % 2));
        zones.dataset.profile = prefs.profile;
    }

    function draw() {
        const count = filtered ? favorites.length : totalImages;
        const current = getSpreadIndices(savedPage);
        const selected = input.valueAsNumber;
        if (saved) {
            saved.setAttribute("aria-pressed", String(filtered));
            saved.querySelector("span").textContent = favorites.length;
            saved.disabled = !favorites.length;
        }
        getElem("jump-all").setAttribute("aria-pressed", String(!filtered));
        dialog.querySelector("[data-block='-1']").disabled = first === 0;
        dialog.querySelector("[data-block='1']").disabled = first + size >= count;
        dialog.querySelector("[data-step='-1']").disabled = selected <= 1;
        dialog.querySelector("[data-step='1']").disabled = selected >= totalImages;
        const submit = input.form.querySelector("[type=submit]");
        submit.disabled = !input.validity.valid;
        submit.textContent = submit.disabled ? (zh ? "跳頁" : "Go") :
            (zh ? "跳至第 " + selected + " 頁" : "Go to " + selected);
        tiles.dir = settings.direction ? "rtl" : "ltr";
        const buttons = [];
        for (let i = first; i < Math.min(first + size, count); i++) {
            const page = filtered ? favorites[i] : i + 1;
            let tile = tiles.querySelector(`[value="${page}"]`);
            if (!tile) {
                tile = document.createElement("button");
                tile.type = "button";
                tile.value = page;
                const img = new Image();
                img.alt = "";
                img.decoding = "async";
                img.fetchPriority = "low";
                tile.append(img, document.createElement("span"));
            }
            tile.lastElementChild.textContent = (favorites.includes(page) ? "★ " : "") + page +
                (current.includes(page - 1) ? (zh ? " · 目前" : " · Now") : "");
            tile.setAttribute("aria-pressed", String(page === selected));
            buttons.push(tile);
        }
        if (tiles.children.length === buttons.length &&
            buttons.every((tile, i) => tile === tiles.children[i])) return;
        tiles.replaceChildren(...buttons);
        // Only use the shared thumbnail manifest. Missing tiles stay numbered.
        pageQueue.getThumbnailIndex().then((index) => {
            for (const tile of buttons) {
                if (!tile.isConnected || tile.firstChild.src) continue;
                const src = pageQueue.thumbnailUrl(index, Number(tile.value) - 1);
                if (src) tile.firstChild.src = src;
            }
        });
    }

    function select(page) {
        input.value = page;
        if (filtered && !favorites.includes(page)) filtered = false;
        first = Math.floor((filtered ? favorites.indexOf(page) : page - 1) / size) * size;
        draw();
    }

    function refreshSaved() {
        favorites = pageFavorites?.pages() || [];
        select(input.validity.valid ? input.valueAsNumber : savedPage + 1);
    }

    function show(name) {
        if (savedPage < 0) return;
        const section = getElem("sheet-" + name);
        for (const panel of dialog.querySelectorAll("section")) panel.hidden = panel !== section;
        getElem("reader-sheet-title").textContent = {
            preferences: zh ? "閱讀偏好" : "Reading preferences",
            gestures: zh ? "手勢指南" : "Gestures",
            jump: zh ? "跳頁" : "Go to page"
        }[name];
        if (name === "jump") {
            filtered = false;
            input.max = totalImages;
            input.value = savedPage + 1;
            refreshSaved();
        }
        if (!dialog.open) dialog.showModal();
        sync();
        dialog.scrollTop = 0;
        dialog.querySelector("[data-close]").focus({preventScroll: true});
    }

    actions.addEventListener("click", (event) => {
        const button = event.target.closest("button");
        if (!button) return;
        if (button === more) {
            more.setAttribute("aria-expanded", String(more.getAttribute("aria-expanded") !== "true"));
            toggleReaderControls(true);
        } else if (button.id === "reader-zoom") {
            window.readerLens.toggle();
        } else {
            show(button.dataset.sheet);
        }
    });

    dialog.addEventListener("click", (event) => {
        if (event.target === dialog && !("closedBy" in dialog)) {
            const rect = dialog.getBoundingClientRect();
            if (event.clientX < rect.left || event.clientX > rect.right ||
                event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
        }
        const button = event.target.closest("button");
        if (!button) return;
        const data = button.dataset;
        if (button.hasAttribute("data-close")) {
            dialog.close();
        } else if (data.sheet) {
            show(data.sheet);
        } else if (data.pref) {
            const value = device.read()[data.pref];
            device.update({[data.pref]: typeof value === "boolean" ? !value : button.value});
        } else if (button === saved || button.id === "jump-all") {
            filtered = button === saved;
            const page = input.validity.valid ? input.valueAsNumber : savedPage + 1;
            select(filtered && !favorites.includes(page) ? favorites[0] : page);
        } else if (button.parentNode === tiles) {
            select(Number(button.value));
        } else if (data.block) {
            first += Number(data.block) * size;
            select(filtered ? favorites[first] : first + 1);
        } else if (data.step) {
            select(Math.max(1, Math.min(totalImages, (input.valueAsNumber || savedPage + 1) + Number(data.step))));
        }
    });
    input.addEventListener("input", () => {
        if (input.validity.valid) select(input.valueAsNumber);
        else draw();
    });
    input.form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (!input.validity.valid) return;
        dialog.close();
        readerNavigation.jump(input.valueAsNumber);
    });
    dialog.addEventListener("close", () => {
        tiles.replaceChildren();
        toggleReaderControls(true);
    });
    getElem("reader-favorite")?.addEventListener("reader-saved-change", () => {
        if (dialog.open && !getElem("sheet-jump").hidden) refreshSaved();
    });
    window.addEventListener("reader-device-change", sync);
    sync();
    return {
        profile: () => device.read().profile,
        lensEnabled: () => device.read().lens,
        active: () => dialog.open
    };
}
