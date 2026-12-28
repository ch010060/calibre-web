/* eslint-env es6 */
/* exported createReaderPreferences, createReaderDevice */

// Scope and overrides belong to this browser and account. A switch restores
// the other set of controls without publishing the current device's values.
function createReaderDevice(profile, save) {
    "use strict";
    const key = "comic-controls:" + (profile ? profile.account : "guest");
    function controls(values) {
        const result = {};
        if (["standard", "turn", "onehand"].includes(values?.profile)) result.profile = values.profile;
        if (typeof values?.lens === "boolean") result.lens = values.lens;
        if (typeof values?.dense === "boolean") result.dense = values.dense;
        return result;
    }

    function stored() {
        try {
            const data = JSON.parse(localStorage.getItem(key));
            return {...controls(data), scope: profile && data?.scope === "account" ? "account" : "device"};
        } catch {
            return {scope: "device"};
        }
    }

    let local = stored();
    let shared = controls(profile?.settings);
    function read() {
        return {profile: "standard", lens: true, dense: false, ...shared,
            ...(local.scope === "device" ? local : {scope: "account"})};
    }

    function notify(before) {
        const after = read();
        if (Object.keys(after).some((field) => before[field] !== after[field])) {
            window.dispatchEvent(new Event("reader-device-change"));
        }
        return after;
    }

    function update(values) {
        const before = read();
        if (profile && ["account", "device"].includes(values.scope)) local.scope = values.scope;
        const patch = controls(values);
        const target = local.scope === "device" ? local : shared;
        for (const field of Object.keys(patch)) {
            if (target[field] === patch[field]) delete patch[field];
        }
        const changed = Object.keys(patch).length;
        Object.assign(target, patch);
        if (changed && target === shared) save(patch);
        if (before.scope !== local.scope || (target === local && changed)) {
            try {
                localStorage.setItem(key, JSON.stringify(local));
            } catch {
                // Private browsing may allow only in-memory overrides.
            }
        }
        return notify(before);
    }

    window.addEventListener("storage", (event) => {
        if (event.key !== key && event.key !== null) return;
        const before = read();
        local = stored();
        notify(before);
    });
    return {canSync: !!profile, read, update, receive(saved) {
        const before = read();
        shared = controls(saved);
        notify(before);
    }};
}

function createReaderPreferences(profile, visit, settings, redraw) {
    "use strict";
    const panel = document.getElementById("reader-settings-sync");
    const status = panel.querySelector("[role=status]");
    const note = status.textContent;
    const error = panel.querySelector("[role=alert]");
    const retry = document.getElementById("reader-settings-retry");
    const trigger = document.getElementById("setting");
    const csrf = document.querySelector("input[name=csrf_token]").value;
    const defaults = {...settings};
    const keys = Object.keys(defaults);
    Object.assign(settings, profile.settings);
    let previous = {...settings};
    let pending = {};
    let saving = null;
    let revision = 0;

    function feedback(message = "") {
        status.textContent = message ? "" : saving ? status.dataset.saving : note;
        error.textContent = message;
        retry.hidden = !message;
        trigger.classList.toggle("sync-error", !!message);
        trigger.title = message || trigger.getAttribute("aria-label");
    }

    async function request(action, patch) {
        const response = await fetch(profile.url, {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
            body: JSON.stringify({account: profile.account, action, settings: patch, visit, sequence: revision}),
            keepalive: action === "save",
            priority: action === "get" ? "low" : "auto"
        });
        if (!response.ok || response.redirected) throw new Error("Reader settings unavailable");
        const data = await response.json();
        if (data.account !== profile.account || !data.settings) throw new Error("Unexpected settings response");
        return data.settings;
    }

    function receive(saved) {
        window.readerDevice.receive(saved);
        const next = {...defaults, ...saved};
        if (typeof next.autoFullscreen === "number") {
            if (window.frameElement && window.parent.CalibreImmersive?.owns(window)) {
                window.parent.CalibreImmersive.preference(profile.account, next.autoFullscreen);
            }
            try {
                sessionStorage.setItem("comic-fullscreen:" + profile.account,
                    JSON.stringify({time: Date.now(), value: next.autoFullscreen}));
            } catch {
                // Returning via BFCache may require a refresh if storage is disabled.
            }
        }
        if (!keys.some((key) => settings[key] !== next[key])) return;
        const sameLayout = ["pageDisplay", "rotateTimes", "fitMode"].every((key) => settings[key] === next[key]);
        Object.assign(settings, next);
        previous = next;
        redraw(sameLayout);
    }

    // Serialize saves. If the user edits another option during a request, only
    // send those newer changes, never a stale snapshot of the whole account.
    async function flush(leaving = false) {
        if ((saving && !leaving) || !Object.keys(pending).length) return;
        // When leaving, the first promise may never resume. Include its edits
        // in a newer keepalive so either arrival order produces the same state.
        saving = {...saving, ...pending};
        pending = {};
        const ticket = ++revision;
        feedback();
        let result;
        try {
            result = await request("save", saving);
        } catch {
            if (ticket !== revision) return;
            pending = {...saving, ...pending};
            saving = null;
            feedback(error.dataset.failed);
            return;
        }
        if (ticket !== revision) return;
        saving = null;
        if (Object.keys(pending).length) return flush();
        feedback();
        receive(result);
    }

    function save() {
        let changed = false;
        for (const key of keys) {
            if (previous[key] !== settings[key]) {
                pending[key] = previous[key] = settings[key];
                changed = true;
            }
        }
        if (changed) flush();
    }

    // Opening a book already includes the account snapshot. Refresh on return,
    // discarding any read that predates a local edit or a newer refresh.
    async function refresh() {
        if (saving || document.hidden) return;
        if (Object.keys(pending).length) return flush();
        const ticket = ++revision;
        try {
            const saved = await request("get");
            if (ticket !== revision) return;
            feedback();
            receive(saved);
        } catch {
            if (ticket === revision) feedback(error.dataset.refresh);
        }
    }

    retry.addEventListener("click", refresh);
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("focus", refresh);
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) refresh();
    });
    window.addEventListener("pagehide", () => flush(true));
    window.readerDevice = createReaderDevice(profile, (patch) => {
        Object.assign(pending, patch);
        flush();
    });
    return {save};
}
