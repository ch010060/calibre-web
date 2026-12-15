/* eslint-env es6 */
/* exported createReaderPreferences */

function createReaderPreferences(profile, settings, redraw) {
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
    let saving = false;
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
            body: JSON.stringify({account: profile.account, action, settings: patch}),
            keepalive: action === "save",
            priority: action === "get" ? "low" : "auto"
        });
        if (!response.ok || response.redirected) throw new Error("Reader settings unavailable");
        const data = await response.json();
        if (data.account !== profile.account || !data.settings) throw new Error("Unexpected settings response");
        return data.settings;
    }

    function receive(saved) {
        const next = {...defaults, ...saved};
        if (!keys.some((key) => settings[key] !== next[key])) return;
        Object.assign(settings, next);
        previous = next;
        redraw();
    }

    // Serialize saves. If the user edits another option during a request, only
    // send those newer changes, never a stale snapshot of the whole account.
    async function flush() {
        if (saving) return;
        saving = true;
        revision++;
        feedback();
        let result;
        while (Object.keys(pending).length) {
            const patch = pending;
            pending = {};
            try {
                result = await request("save", patch);
            } catch {
                pending = {...patch, ...pending};
                saving = false;
                feedback(error.dataset.failed);
                return;
            }
        }
        saving = false;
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
    window.addEventListener("pagehide", () => {
        // A keepalive covers the active request, but a page being discarded
        // may never run its continuation to send the edits queued behind it.
        if (saving && Object.keys(pending).length) {
            request("save", pending).catch(() => {});
        }
    });
    return {save};
}
