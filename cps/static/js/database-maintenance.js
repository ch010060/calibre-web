(function initMaintenance() {
    "use strict";
    const root = document.getElementById("db-maintenance");
    if (!root) return;
    const get = (selector) => root.querySelector(selector);
    const text = (zh, en) => root.dataset.zh === "1" ? zh : en;
    const dialog = get("dialog");
    const review = get("[data-review]");
    const status = get("[data-status]");
    const jobs = root.querySelectorAll("[data-job]");
    const titles = {
        backup: text("資料庫備份", "Database backup"),
        scan: text("失聯資料掃描", "Reference scan"),
        cleanup: text("失聯資料清理", "Cleanup")
    };
    const names = {
        "book_shelf_link": "書架成員", "book_read_link": "已讀狀態", bookmark: "書籤",
        "archived_book": "封存標記", downloads: "下載紀錄", "comic_spread": "跨頁校正",
        "comic_history": "漫畫閱讀歷史", "home_signal": "首頁偏好", "personal_shelf": "最愛與想讀",
        "personal_page_favorite": "收藏頁面", "ai_tag": "AI 辨識標籤", "kobo_synced_books": "Kobo 同步",
        "kobo_reading_state": "Kobo 閱讀狀態", "kobo_bookmark": "Kobo 書籤", "kobo_statistics": "Kobo 統計"
    };
    const errors = {
        changed: text("掃描已過期或資料已變動，請重新掃描。", "Data changed or preview expired. Scan again."),
        empty: text("書庫為空，已停止清理。", "Empty library. Cleanup blocked."),
        library: text("請確認本機書庫路徑與識別碼。", "Check the local library path and identity."),
        integrity: text("資料庫完整性檢查未通過。", "Database integrity check failed."),
        backup: text("請檢查備份目錄和權限。", "Check the backup folder and permissions."),
        busy: text("資料庫忙碌，請稍後重試。", "Database busy. Try again later."),
        unavailable: text("工作失敗，請確認磁碟掛載、空間與權限。", "Check storage, available space and permissions.")
    };
    let token;
    let timer;
    let expiry;
    function showReport(state) {
        root.dispatchEvent(new CustomEvent("library-status", {
            bubbles: true, detail: {taskId: state.task_id, running: state.running, last: state.last, latest: state.latest}
        }));
        const scan = state.scan;
        get("[data-latest]").textContent = state.latest ?
            text("最新備份 ", "Latest copy ") + state.latest + " · " + state.backups + text(" 組", " copies") :
            text("尚無完整備份", "No completed copies");
        const report = get("[data-report]");
        const total = get("[data-total]");
        report.hidden = !scan || !!scan.error;
        if (!report.hidden) {
            total.textContent = new Date(scan.time).toLocaleString() + " · " +
                scan.books.toLocaleString() + text(" 本在庫", " catalog books") + " · " +
                scan.missing.toLocaleString() + text(" 個失聯編號", " missing IDs") + " · " +
                (scan.action === "cleanup" ? text("已移除 ", "Removed ") : text("涉及 ", "Affected ")) +
                scan.rows.toLocaleString() + text(" 筆紀錄", " records");
            const list = get("[data-breakdown]");
            list.replaceChildren();
            for (const [key, count] of Object.entries(scan.counts)) {
                if (!count) continue;
                const group = document.createElement("div");
                const dt = document.createElement("dt");
                const dd = document.createElement("dd");
                dt.textContent = text(names[key], key.replace(/_/g, " "));
                dd.textContent = count.toLocaleString();
                group.append(dt, dd);
                list.append(group);
            }
        }
        token = state.token;
        review.disabled = !token;
        clearTimeout(expiry);
        if (token) {
            expiry = setTimeout(() => {
                review.disabled = true;
                token = null;
                status.textContent = errors.changed;
            }, state.expires * 1000);
        }
        if (state.running) {
            status.textContent = titles[state.running] + " · ";
            const phase = document.createElement("span");
            phase.dataset.taskId = state.task_id || "";
            phase.textContent = text("確認狀態中…", "Checking status…");
            status.append(phase);
            phase.dispatchEvent(new CustomEvent("monitor-status", {bubbles: true}));
            timer = setTimeout(() => requestMaintenance(), 1200);
        } else {
            const last = state.last;
            status.textContent = last ? new Date(last.time).toLocaleString() + " · " + titles[last.action] +
                " · " + (last.error ? errors[last.error] || errors.unavailable : text("完成", "Finished")) : "";
            for (const button of jobs) button.disabled = false;
        }
    }

    async function requestMaintenance(payload) {
        clearTimeout(timer);
        clearTimeout(expiry);
        review.disabled = true;
        for (const button of jobs) button.disabled = true;
        const options = {cache: "no-store"};
        if (payload) {
            options.method = "POST";
            options.headers = {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf};
            options.body = JSON.stringify(payload);
        }
        try {
            const reply = await fetch(root.dataset.url, options);
            if (reply.status === 409) {
                root.dispatchEvent(new CustomEvent("library-status", {bubbles: true}));
                status.textContent = errors.changed;
                get("[data-report]").hidden = true;
                for (const button of jobs) button.disabled = false;
                return;
            }
            if (!reply.ok || reply.redirected) throw new Error();
            showReport(await reply.json());
        } catch {
            root.dispatchEvent(new CustomEvent("library-status", {bubbles: true}));
            status.textContent = text("無法確認任務狀態，請重新整理頁面。", "Refresh the page to check job status.");
        }
    }
    for (const button of jobs) {
        button.addEventListener("click", () => requestMaintenance({action: button.dataset.job}));
    }
    review.addEventListener("click", () => {
        get("[data-impact]").textContent = get("[data-total]").textContent;
        get("input[type=checkbox]").checked = false;
        dialog.showModal();
    });
    get("[data-cancel]").addEventListener("click", () => dialog.close());
    get("form").addEventListener("submit", (event) => {
        event.preventDefault();
        dialog.close();
        if (token) requestMaintenance({action: "cleanup", token, confirm: true});
    });
    requestMaintenance();
})();
