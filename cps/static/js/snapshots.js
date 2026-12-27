(function initSnapshots() {
    "use strict";
    const open = document.getElementById("snapshot-open");
    if (!open) return;
    const root = document.getElementById("db-maintenance");
    const text = (zh, en) => root.dataset.zh === "1" ? zh : en;
    const dialog = document.getElementById("snapshot-dialog").content.querySelector("dialog");
    if (!dialog.showModal) return;
    document.body.append(dialog);
    const get = (selector) => dialog.querySelector(selector);
    const history = get("[data-history]");
    const review = get("[data-review-restore]");
    const confirm = get("[data-restore]");
    const check = get("input");
    const message = get("[data-message]");
    const kinds = {
        manual: text("手動", "Manual"),
        daily: text("每日", "Daily"),
        cleanup: text("清理前", "Before cleanup"),
        restore: text("還原前", "Before restore"),
        legacy: text("舊版", "Legacy")
    };
    const errors = {
        changed: text("資料已變更或預覽已過期，請重新預覽。", "Data changed or preview expired. Preview again."),
        busy: text("資料庫忙碌，請關閉 Calibre 後重試。", "Database busy. Close Calibre and retry."),
        empty: text("書庫為空，請確認書庫已完整掛載。", "Empty library. Check the library mount."),
        added: text("為保留新增的書籍，請改選較新的快照。", "Choose a newer snapshot to protect newly added books."),
        conflict: text("書籍編號、路徑或格式不符，無法還原。", "Book identity, path or format changed. Restore blocked."),
        files: text("在庫書籍缺少原檔，請先檢查書庫。", "Files are missing for current books. Check the library first."),
        incompatible: text("資料庫版本不符，無法還原。", "Incompatible database version."),
        ["creator_mismatch"]: text("快照與目前的作者資料庫清單不同。為保護人工設定，請改選清單相符的快照。", "Creator databases differ. Choose a matching snapshot to protect manual edits."),
        library: text("快照與目前書庫不符，請確認書庫位置。", "Snapshot belongs to another library. Check the library path."),
        integrity: text("資料庫完整性檢查未通過。", "Database integrity check failed."),
        unsupported: text("目前環境不支援此操作。", "This operation is unavailable in this environment."),
        backup: text("快照存取失敗，請檢查備份位置與權限。", "Check the backup folder and permissions."),
        invalid: text("快照無效，請重新整理。", "Invalid snapshot. Refresh the page."),
        interrupted: text("還原中斷，請檢查伺服器紀錄。", "Restore interrupted. Check the server logs."),
        cancelled: text("已取消還原。", "Restore cancelled."),
        rollback: text("已回復到還原前的狀態，請檢查伺服器紀錄。", "Changes were rolled back. Check the server logs."),
        unavailable: text("請檢查書庫掛載、空間與權限。", "Check library storage and permissions.")
    };
    let generation = 0;
    let expiry;
    let selected;
    let token;

    async function request(action, restoreRun) {
        const options = {cache: "no-store"};
        if (action) {
            options.method = "POST";
            options.headers = {"Content-Type": "application/json", "Accept": "application/json", "X-CSRFToken": root.dataset.csrf};
            options.body = JSON.stringify(action);
        }
        if (!action && AbortSignal.timeout) options.signal = AbortSignal.timeout(10000);
        const response = await fetch(open.dataset.url, options);
        if (response.status === 403 && !response.redirected && restoreRun === generation && window.householdReauth) {
            const result = await response.json();
            if (result.error === "reauth_required") {
                if (restoreRun !== generation || !dialog.open || !await window.householdReauth()
                    || restoreRun !== generation || !dialog.open) throw new Error("cancelled");
                // Retry only this confirmed restore and never a second time.
                return request(action);
            }
        }
        if (response.redirected || [401, 403].includes(response.status)) throw new Error("login");
        const result = await response.json();
        if (!response.ok || result.error) throw new Error(result.error || "unavailable");
        return result;
    }

    function notice(value, warning = false) {
        message.textContent = value;
        message.classList.toggle("snap-warning", warning);
    }

    function start(value) {
        clearTimeout(expiry);
        token = null;
        check.checked = false;
        confirm.disabled = true;
        review.hidden = history.hidden = get("[data-reload]").hidden = true;
        notice(value);
        get("[data-close]").focus();
        dialog.scrollTop = 0;
        return ++generation;
    }

    function failure(error) {
        notice(errors[error.message] || text("無法確認狀態，請重新整理並確認已登入。", "Refresh the page and check your sign-in."), true);
        get("[data-reload]").hidden = false;
    }

    function showResult(last) {
        if (last.status === "success") {
            notice(text("還原完成，自動略過 ", "Restore complete. Skipped ") + last.skipped + text(" 本已刪除的書籍。", " deleted books."));
        } else {
            notice(text("還原未完成。", "Restore incomplete. ") + (errors[last.error] || errors.unavailable), true);
        }
    }

    async function waitForRestart(run, id) {
        notice(text("等待伺服器重新啟動。完成後可能需要重新登入。", "Waiting for the server to restart. You may need to sign in again."));
        const deadline = Date.now() + 90000;
        while (Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 1500));
            if (run !== generation) return;
            try {
                const {last} = await request();
                if (run !== generation) return;
                if (last && last.id === id && last.status !== "pending") {
                    showResult(last);
                    get("[data-reload]").hidden = false;
                    return;
                }
            } catch (error) {
                // Restart may briefly interrupt the connection or invalidate this login.
                if (error.message === "login") break;
            }
        }
        if (run === generation) failure(new Error());
    }

    function row(item) {
        const tr = document.createElement("tr");
        const date = new Date(item.created).toLocaleString(text("zh-TW", "en"));
        const kind = kinds[item.kind] || kinds.legacy;
        const time = tr.insertCell();
        time.textContent = date;
        const type = document.createElement("small");
        type.textContent = kind;
        time.append(type);
        const info = tr.insertCell();
        info.textContent = item.books === null ? "—" : item.books.toLocaleString() + text(" 本", " books");
        if (item.valid !== false && Number.isInteger(item.creator_count)) {
            const scope = document.createElement("small");
            scope.textContent = item.creator_count ? text("作者資料庫 × ", "Creator DBs × ") + item.creator_count :
                text("僅帳號與書庫", "Accounts and catalog only");
            info.append(scope);
        }
        const size = document.createElement("small");
        size.textContent = item.bytes < 1048576 ? (item.bytes / 1024).toFixed(1) + " KiB" :
            (item.bytes / 1048576).toFixed(1) + " MiB";
        info.append(size);
        const status = tr.insertCell();
        status.textContent = item.valid === null ? text("待驗證", "Unverified") :
            item.valid ? text("檔案資訊相符", "Manifest matches") : text("驗證失敗", "Invalid");
        if (item.valid === true) status.className = "snap-ok";
        if (item.valid === false || item.expires) status.className = "snap-warning";
        const policy = document.createElement("small");
        if (item.expires) policy.textContent = text("待淘汰", "Expiring");
        else if (item.protected) policy.textContent = text("受保護", "Protected");
        status.append(policy);
        if (item.valid !== false && item.creator_match === false) {
            const mismatch = document.createElement("small");
            mismatch.textContent = text("作者範圍不符", "Creator scope differs");
            status.className = "snap-warning";
            status.append(mismatch);
        }
        const actions = tr.insertCell();
        const pin = document.createElement("button");
        pin.type = "button";
        pin.dataset.pin = "";
        pin.disabled = item.valid === false;
        pin.setAttribute("aria-pressed", item.pinned);
        pin.textContent = text("永久保留", "Pin");
        pin.setAttribute("aria-label", pin.textContent + " " + date);
        pin.onclick = () => load({action: "pin", id: item.id, pinned: !item.pinned});
        const view = document.createElement("button");
        view.type = "button";
        view.dataset.preview = "";
        view.textContent = text("預覽還原", "Preview restore");
        view.setAttribute("aria-label", view.textContent + " " + date);
        view.disabled = item.valid === false;
        view.onclick = () => preview(item.id, date + " · " + kind);
        actions.append(pin, view);
        return tr;
    }

    async function load(pin) {
        const scroll = pin ? dialog.scrollTop : 0;
        const run = start(text("正在讀取快照…", "Loading snapshots…"));
        try {
            if (pin) await request(pin);
            const {snapshots, automatic, last} = await request();
            if (run !== generation) return;
            if (last && last.status === "pending") return waitForRestart(run, last.id);
            notice("");
            if (last) {
                showResult(last);
                message.textContent = text("上次", "Last restore · ") + message.textContent;
            }
            get("[data-summary]").textContent = snapshots.length + text(" 組快照", " snapshots");
            get("[data-auto]").textContent = automatic ? text("每日自動維護", "Daily maintenance on") : text("自動維護已停用", "Daily maintenance off");
            get("table").hidden = !snapshots.length;
            get("tbody").replaceChildren(...snapshots.map(row));
            history.hidden = false;
            if (pin) {
                const index = snapshots.findIndex((entry) => entry.id === pin.id);
                dialog.scrollTop = scroll;
                if (index >= 0) get("tbody").rows[index].querySelector("button").focus();
            }
        } catch (error) {
            if (run === generation) failure(error);
        }
    }

    async function preview(id, label) {
        const run = start(text("正在驗證快照並比對書庫…", "Verifying snapshot and comparing catalogs…"));
        try {
            const data = await request({action: "preview", id});
            if (run !== generation) return;
            selected = id;
            get("[data-selected]").textContent = label;
            for (const key of ["books", "current", "skipped"]) {
                get("[data-" + key + "]").textContent = data[key].toLocaleString();
            }
            token = data.ready && data.token;
            get("[data-creator-restore]").hidden = !data.creator_count;
            confirm.hidden = get("[data-ready]").hidden = !token;
            if (!token) {
                let detail = errors[data.reason] || errors.unavailable;
                if (data.added) detail += text(" 新增 ", " New books · ") + data.added + text(" 本", "");
                if (data.missing_files) detail += text(" 缺少原檔 ", " Missing files · ") + data.missing_files;
                notice(detail, true);
            } else {
                notice("");
                expiry = setTimeout(() => {
                    token = null;
                    confirm.disabled = true;
                    notice(errors.changed, true);
                    dialog.scrollTop = 0;
                }, 600000);
            }
            review.hidden = false;
            get("[data-back]").focus({preventScroll: true});
        } catch (error) {
            if (run === generation) failure(error);
        }
    }

    confirm.onclick = async () => {
        if (!token || !check.checked) return;
        const action = {action: "restore", id: selected, token, confirm: true};
        const run = start(text("正在準備還原，請勿編輯書庫。", "Preparing restore. Keep the catalog closed."));
        try {
            await request(action, run);
            if (run === generation) await waitForRestart(run, action.id);
        } catch (error) {
            if (run === generation) failure(error);
        }
    };
    check.onchange = () => {
        confirm.disabled = !token || !check.checked;
    };
    get("[data-back]").onclick = () => load();
    get("[data-close]").onclick = () => dialog.close();
    get("[data-reload]").onclick = () => location.reload();
    dialog.onclose = () => {
        ++generation;
        clearTimeout(expiry);
        token = null;
    };
    open.hidden = false;
    open.onclick = () => {
        dialog.showModal();
        load();
    };
})();
