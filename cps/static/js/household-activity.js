/* The server decides whether the remembered session is locked. Other tabs
   and navigation snapshots never unlock the page on their own. */
(function () {
    "use strict";

    const data = document.currentScript.dataset;
    const reader = data.reader === "1";
    const channel = window.BroadcastChannel && new window.BroadcastChannel("household-activity");
    const root = document.documentElement;
    const logout = document.getElementById("logout");
    const lockNow = document.getElementById("pk-lock-now");
    const link = document.createElement("a");
    let minutes = Number(data.minutes);
    let timer;
    let pending = false;
    let last = 0;
    let leaving = false;

    function goToLock() {
        leaving = true;
        root.style.visibility = "hidden";
        const next = location.pathname + location.search + location.hash;
        location.replace(data.base + "/locked?next=" + encodeURIComponent(next));
    }
    function schedule(seconds) {
        clearTimeout(timer);
        if (minutes > 0) {
            timer = setTimeout(check, Math.max(1, seconds) * 1000);
        }
    }
    async function check() {
        try {
            const response = await fetch(data.base + "/status", {cache: "no-store", redirect: "error"});
            if (response.status === 401) {
                location.reload();
                return false;
            }
            if (!response.ok) {
                throw new Error("Status not available");
            }
            const result = await response.json();
            if (data.user && String(result.user_id) !== data.user) {
                location.reload();
                return false;
            }
            if (result.locked || leaving) {
                if (!leaving) {
                    goToLock();
                }
                return false;
            }
            minutes = result.minutes;
            data.csrf = result.csrf || data.csrf;
            showLockActions(result.lockable);
            schedule(result.remaining);
            root.style.visibility = "";
            return true;
        } catch (error) {
            // On network interruption, never uncover a suspended page.
            if (minutes || root.style.visibility === "hidden") {
                goToLock();
            }
            return false;
        }
    }
    async function send(path, retry = true) {
        const response = await fetch(data.base + path, {
            method: "POST", cache: "no-store", redirect: "error", body: "{}",
            headers: {"Content-Type": "application/json", "X-CSRFToken": data.csrf}
        });
        if (response.status === 400 && retry && await check()) {
            return send(path, false);
        }
        if (response.status === 423) {
            goToLock();
        } else if (response.status === 401) {
            location.reload();
        }
        return response.ok;
    }
    async function record() {
        if (!minutes || document.hidden || leaving || pending || Date.now() - last < 60000) {
            return;
        }
        pending = true;
        try {
            if (await send("/activity")) {
                last = Date.now();
                schedule(minutes * 60);
            }
        } catch (error) {
            // Keep the existing expiry timer.
        } finally {
            pending = false;
        }
    }

    const item = document.createElement("li");
    item.className = "dropdown";
    function showLockActions(available) {
        item.hidden = !available;
        if (lockNow) {
            lockNow.hidden = !available;
        }
    }
    item.append(link);
    if (logout) {
        link.href = "#";
        link.id = "pk-lock";
        const icon = document.createElement("span");
        icon.className = "glyphicon glyphicon-lock";
        link.append(icon, " " + data.label);
        logout.parentElement.before(item);
    }
    async function lockLibrary(event) {
        event.preventDefault();
        try {
            if (await send("/lock")) {
                if (channel) {
                    channel.postMessage("locked");
                }
                goToLock();
                return;
            }
        } catch (error) {
            // The page must not claim the lock worked if the server was unreachable.
        }
        if (!leaving) {
            window.alert(document.documentElement.lang.startsWith("zh") ? "鎖定失敗，請重新整理頁面。" : "Could not lock. Reload this page.");
        }
    }
    link.onclick = lockLibrary;
    if (lockNow) {
        lockNow.onclick = lockLibrary;
    }
    showLockActions(data.lockable === "1");
    if (channel) {
        channel.onmessage = (event) => {
            if (event.data === "locked") {
                goToLock();
            } else {
                check();
            }
        };
    }
    window.addEventListener("household-settings", () => {
        if (channel) {
            channel.postMessage("settings");
        }
        check();
    });
    window.addEventListener("pagehide", () => {
        root.style.visibility = "hidden";
    });
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) {
            leaving = false;
            check();
        }
    });
    document.addEventListener("visibilitychange", async () => {
        if (document.hidden) {
            root.style.visibility = "hidden";
        } else if (await check()) {
            record();
        }
    });
    for (const type of ["pointerdown", "keydown", "wheel", "touchstart"]) {
        document.addEventListener(type, (event) => {
            if (event.isTrusted) {
                record();
            }
        }, {passive: true, capture: true});
    }
    if (reader) {
        setInterval(record, 60000);
    }
    if (minutes && !document.hidden) {
        record();
        schedule(minutes * 60);
    }
}());
