(function () {
    "use strict";
    const {account, url} = document.currentScript.dataset;
    const root = document.documentElement.dataset;
    const control = document.getElementById("library-continuous");
    const status = document.getElementById("library-continuous-status");
    const channel = "library-continuous." + account;
    let revision = 0;
    let saving = false;

    function receive(enabled) {
        if (control) control.checked = enabled;
        const value = enabled ? "1" : "0";
        if (root.continuous === value) return;
        root.continuous = value;
        window.dispatchEvent(new CustomEvent("library-continuous", {detail: enabled}));
    }

    async function request(options) {
        const response = await fetch(url, options);
        if (!response.ok || response.redirected) throw new Error();
        const {enabled} = await response.json();
        if (typeof enabled !== "boolean") throw new Error();
        return enabled;
    }

    async function refresh() {
        if (document.hidden || saving) return;
        const current = ++revision;
        try {
            const enabled = await request({cache: "no-store", priority: "low"});
            if (current === revision) receive(enabled);
        } catch {
            // Retain the last confirmed preference when restored offline.
        }
    }
    // A BFCache restore can fire both events before the first visible frame.
    let restoreFrame;
    function scheduleRefresh() {
        cancelAnimationFrame(restoreFrame);
        if (!document.hidden) restoreFrame = requestAnimationFrame(refresh);
    }
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) scheduleRefresh();
    });
    document.addEventListener("visibilitychange", scheduleRefresh);
    window.addEventListener("storage", (event) => {
        if (event.key === channel && event.newValue !== null) refresh();
    });

    if (!control) return;
    control.disabled = false;
    control.addEventListener("change", async () => {
        saving = true;
        revision++;
        control.disabled = true;
        status.textContent = "";
        try {
            receive(await request({
                method: "POST",
                headers: {"Content-Type": "application/json", "X-CSRFToken": control.dataset.token},
                body: JSON.stringify({enabled: control.checked})
            }));
            status.textContent = control.dataset.saved;
        } catch {
            control.checked = root.continuous !== "0";
            status.textContent = control.dataset.error;
            return;
        } finally {
            control.disabled = false;
            saving = false;
        }
        try {
            localStorage.setItem(channel, String(Date.now()));
            localStorage.removeItem(channel);
        } catch {
            // Restricted storage only prevents immediate updates in other tabs.
        }
    });
})();
