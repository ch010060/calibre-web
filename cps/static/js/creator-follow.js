(function () {
    "use strict";
    const api = document.currentScript.dataset.api;
    const meta = document.querySelector("meta[name=personal-shelves-url]");
    const center = document.querySelector("[data-follow-center]");
    const controls = Array.from(document.querySelectorAll(".cf-buttons"));
    if (!center && !controls.length) return;
    const zh = meta.dataset.zh === "1";
    const keys = Array.from(new Set(controls.map((el) => el.dataset.cfKey)));
    const states = new Map();
    const channel = window.BroadcastChannel ? new BroadcastChannel(api) : null;
    let pending = 0;
    let generation = 0;
    let loading = false;

    async function request(query, body) {
        const response = await fetch(api + query, {
            cache: "no-store",
            method: body ? "POST" : "GET",
            headers: body ? {"Content-Type": "application/json", "X-CSRFToken": meta.dataset.csrf} : {},
            body: body ? JSON.stringify(body) : null
        });
        if (!response.ok) throw new Error(String(response.status));
        return response.json();
    }

    function showError(error) {
        const alert = document.createElement("div");
        alert.className = "cf-alert";
        alert.setAttribute("role", "alert");
        alert.textContent = error.message === "409" ?
            (zh ? "其他裝置已更新，請確認目前狀態後再試。" : "State changed. Check the latest status and retry.") :
            (zh ? "無法同步收藏，請稍後再試。" : "Unable to sync. Try again later.");
        document.body.append(alert);
        setTimeout(() => alert.remove(), 4500);
    }

    function paint(el) {
        const state = states.get(el.dataset.cfKey);
        if (!state) return;
        const active = state.mode !== "off";
        const on = state.mode === "on";
        function button(selector, pressed, disabled, label) {
            const btn = el.querySelector(selector);
            if (!btn) return;
            btn.disabled = disabled;
            btn.title = label + " · " + el.dataset.cfName;
            btn.setAttribute("aria-label", btn.title);
            btn.setAttribute("aria-pressed", String(pressed));
        }
        button(".cf-star", active, false, active ? (zh ? "取消收藏" : "Unfollow") : (zh ? "收藏並通知新作" : "Follow"));
        button(".cf-bell", on, !active, on ? (zh ? "暫停新作通知" : "Pause notifications") :
            (zh ? "開啟新作通知" : "Enable notifications"));
    }

    async function refresh(initial = false) {
        if (pending || loading || document.hidden) return;
        loading = true;
        const ticket = generation;
        try {
            if (center) {
                const result = await request("");
                if (ticket !== generation) return;
                if (result.sync !== center.dataset.sync) return location.reload();
                if (!initial) return;
                result.follows.forEach((row) => states.set(row.key, row));
            }
            const batch = keys.filter((k) => !center || !states.has(k));
            for (let i = 0; i < batch.length; i += 100) {
                const rows = await request("&keys=" + encodeURIComponent(batch.slice(i, i + 100).join(",")));
                if (ticket !== generation) return;
                Object.entries(rows).forEach(([key, row]) => states.set(key, row));
            }
            controls.forEach(paint);
        } catch (error) {
            if (initial) showError(error);
        } finally {
            loading = false;
        }
    }

    controls.forEach((el) => el.addEventListener("click", async (event) => {
        const button = event.target.closest("button");
        if (!button || button.disabled) return;
        const state = states.get(el.dataset.cfKey);
        const mode = button.matches(".cf-star") ? (state.mode === "off" ? "on" : "off") :
            (state.mode === "on" ? "paused" : "on");
        generation++;
        pending++;
        el.querySelectorAll("button").forEach((btn) => {
            btn.disabled = true;
        });
        try {
            const updated = await request("", {key: state.key, revision: state.revision, mode});
            channel?.postMessage("update");
            if (center) return location.reload();
            states.forEach((row, k) => {
                if (row.key === updated.key) states.set(k, updated);
            });
            controls.forEach(paint);
        } catch (error) {
            showError(error);
            paint(el);
            if (center && error.message === "409") location.reload();
        } finally {
            pending--;
            if (!center) refresh();
        }
    }));

    window.CreatorFollow = {
        async seen(ids) {
            pending++;
            generation++;
            try {
                const result = await request("", {seen: ids});
                if (center) {
                    const entries = center.querySelectorAll(".cc-entry");
                    if (entries.length !== result.items.length || result.items.some((item, i) =>
                        item.uuid !== entries[i].dataset.uuid) || result.follows.some((row) =>
                        row.revision !== states.get(row.key)?.revision)) {
                        location.reload();
                    } else {
                        center.dataset.sync = result.sync;
                    }
                }
                channel?.postMessage("seen");
                return result;
            } finally {
                pending--;
            }
        }
    };
    const sync = () => refresh(!states.size);
    if (channel) channel.onmessage = sync;
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) sync();
    });
    document.addEventListener("visibilitychange", sync);
    window.addEventListener("focus", sync);
    if (center) setInterval(sync, 30000);
    refresh(true);
}());
