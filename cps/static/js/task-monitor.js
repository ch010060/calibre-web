(function taskMonitor() {
    "use strict";
    const root = document.querySelector("#task-monitor, #tm-preview");
    const compact = root.id === "tm-preview";
    const dashboard = root.closest("#admin-dashboard");
    const aliasErrors = JSON.parse(document.querySelector("[data-alias-errors]")?.dataset.aliasErrors || "{}");
    const get = (selector) => root.querySelector(selector);
    const t = (zh, en) => root.dataset.zh === "1" ? zh : en;
    const coverageErrors = {
        "coverage/missing": t("仍有縮圖缺漏", "Missing thumbnails"),
        "coverage/source": t("縮圖來源異常", "Invalid thumbnail sources"),
        "coverage/changed": t("驗證期間書庫已變動", "Library changed during verification"),
        "coverage/failed": t("縮圖驗證失敗", "Thumbnail verification failed")
    };
    const states = {
        queued: t("排隊中", "Queued"), running: t("執行中", "Running"), stopping: t("正在取消", "Stopping"),
        done: t("已完成", "Completed"), partial: t("部分失敗", "Partial failure"), failed: t("失敗", "Failed"),
        stopped: t("已停止", "Stopped"), cancelled: t("已取消", "Cancelled"),
        interrupted: t("已中斷", "Interrupted"), skipped: t("已略過", "Skipped")
    };
    const sources = {
        scheduled: t("排程", "Schedule"), manual: t("手動", "Manual"),
        auto: t("自動", "Automatic"), activity: t("使用者活動", "Activity")
    };
    const names = {
        DailyMaintenance: "每日自動維護", TaskGenerateContentThumbnails: "內頁補圖",
        TaskGenerateCoverThumbnails: "封面補圖", TaskGenerateSeriesThumbnails: "系列封面",
        TaskMigrateContentThumbnailCache: "遷移舊版快取", TaskClearCoverThumbnailCache: "清除封面快取",
        TaskReconnectDatabase: "重新連線", TaskRead: "閱讀", TaskUpload: "上傳", TaskConvert: "格式轉換",
        TaskEmail: "寄送郵件", TaskBackupMetadata: "OPF 書目備份",
        CacheMaintenance: {scan: "掃描縮圖快取", cleanup: "清理縮圖快取", covers: "封面補圖",
            pages: "內頁補圖", migrate: "遷移舊版快取", inventory: "快取盤點"},
        TaskDatabaseMaintenance: {backup: "整組備份", scan: "掃描失聯資料", cleanup: "清理失聯資料"},
        SearchMaintenance: {scan: "掃描索引差異", rebuild: "重建索引", sync: "同步索引", repair: "補齊 AI 向量"},
        ReviewTask: {list: "列出未確認項目", scan: "檢視未確認項目", quarantine: "隔離未確認項目"}
    };
    const labels = {
        database: "備份與清理", search: "索引同步", cache: "快取盤點", reconnect: "重新連線",
        covers: "封面補圖", pages: "內頁補圖", series: "系列封面", coverage: "縮圖驗證", retention: "快照淘汰",
        "verify_db": "驗證資料庫", "compare_db": "比對備份", "copy_app": "備份帳號資料", "copy_catalog": "備份書庫目錄",
        "hash_file": "檢查檔案雜湊", "scan_links": "掃描失聯紀錄", "cleanup_links": "清理失聯紀錄",
        snapshots: "盤點快照", expire: "淘汰過期快照", inventory: "盤點快取", "scan_covers": "檢查封面縮圖",
        "scan_pages": "檢查內頁縮圖", "clean_cache": "清理快取", catalog: "讀取書目", index: "讀取索引",
        "compare_index": "比對索引", "upload_index": "更新索引", "remove_index": "移除失聯索引",
        "scan_aliases": "比對跨語別名", "sync_aliases": "同步跨語別名",
        "aliases_changed": "待同步別名", "aliases_updated": "已更新別名",
        "scan_vectors": "檢查 AI 向量", "repair_vectors": "補齊 AI 向量", "verify_vectors": "驗證 AI 向量",
        repaired: "已補齊向量", "vector_missing": "缺少向量", embedded: "已有向量",
        "wait_index": "等待搜尋服務", "verify_index": "驗證索引", archive: "封存未確認項目", fingerprint: "核對檔案",
        migrate: "遷移舊版快取", "clear_covers": "清除封面快取", convert: "轉檔", "mail_prepare": "準備郵件",
        "mail_send": "寄送郵件", "mail_wait": "等待伺服器確認", "metadata_mark": "標記書目", metadata: "匯出書目",
        checked: "已檢查", missing: "缺少", failed: "失敗", removed: "已移除", uploaded: "已更新",
        unknown: "未確認", generated: "已產生", migrated: "已遷移", skipped: "已跳過", books: "本", files: "個檔案",
        "db_pages": "個資料庫頁面", documents: "份文件", records: "筆紀錄", bytes: "位元組"
    };
    function title(task) {
        const label = names[task.kind];
        return t((typeof label === "string" ? label : label && label[task.action]) || task.name, task.name);
    }
    function describe(key) {
        const en = (key || "").replace(/_/g, " ");
        return t(labels[key] || en, en.charAt(0).toUpperCase() + en.slice(1));
    }
    function element(tag, content, style) {
        const el = document.createElement(tag);
        if (content) el.textContent = content;
        if (style) el.className = style;
        return el;
    }
    const num = (n) => n.toLocaleString();
    const stamp = (iso) => iso ? iso.slice(0, 19).replace("T", " ") : "—";
    function duration(ms) {
        if (!Number.isFinite(ms)) return "—";
        if (ms < 1000) return Math.round(ms) + t(" 毫秒", " ms");
        if (ms < 60000) return (Math.floor(ms / 100) / 10) + t(" 秒", " s");
        const seconds = Math.floor(ms / 1000);
        return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
            .map((n) => String(n).padStart(2, "0")).join(":");
    }
    function state(task) {
        const el = element("span", states[task.state] || task.state, "tm-state");
        el.dataset.state = task.state;
        return el;
    }
    function coverageReport(counts) {
        const parts = [];
        for (const key of ["covers", "pages"]) {
            const total = counts[key];
            const missing = counts["missing_" + key];
            if (!Number.isSafeInteger(total) || !Number.isSafeInteger(missing) || missing < 0 || missing > total) return "";
            const label = key === "covers" ? t("封面 ", "Covers ") : t("內頁 ", "Pages ");
            parts.push(label + num(total - missing) + " / " + num(total) + t("，缺少 ", ", missing ") + num(missing));
        }
        if (counts.bad_sources) parts.push(t("原始封面異常 ", "Invalid cover sources ") + num(counts.bad_sources));
        if (counts.bad_archives) parts.push(t("漫畫檔案異常 ", "Invalid archives ") + num(counts.bad_archives));
        return parts.join(" · ");
    }
    function report(task) {
        const counts = task.counts || {};
        // A stopped scan can have a running page count but no verified totals.
        if (task.label === "coverage" || task.name === "coverage") {
            const result = coverageReport(counts);
            if (result) return result;
        }
        const parts = [];
        const hasPage = Number.isFinite(counts.page) && counts.pages > 0;
        if (hasPage) parts.push(t("當本頁數 ", "Current book ") + counts.page + " / " + counts.pages);
        for (const [key, n] of Object.entries(counts)) {
            if (!Number.isFinite(n) || key === "page" || (key === "pages" && hasPage)) continue;
            parts.push((key === "pages" ? t("頁數", "Pages") : describe(key)) + " " + num(n));
        }
        return parts.join("　·　");
    }
    function amount(task) {
        if (!Number.isFinite(task.done) || task.unit === "percent") return "";
        const units = {series: "個系列", snapshots: "組快照", pages: "頁"};
        const total = task.total > 0 ? " / " + num(task.total) : "";
        return num(task.done) + total + " " + t(units[task.unit] || describe(task.unit), task.unit || "");
    }
    function steps(task) {
        const list = element("div", null, "tm-steps");
        const phases = new Map((task.steps || []).map((step) => [step.name, step]));
        const ongoing = ["running", "stopping"].includes(task.state);
        const sequence = new Set([...(task.planned || []), ...phases.keys()]);
        for (const name of sequence) {
            const step = phases.get(name) || {name, state: ongoing ? "pending" : "skipped"};
            const node = element("div");
            node.dataset.state = step.state;
            node.append(element("b", describe(step.name)), element("small", [
                states[step.state] || t("尚未開始", "Pending"),
                Number.isFinite(step.duration_ms) && step.state !== "queued" ? duration(step.duration_ms) : ""
            ].filter(Boolean).join(" · ")));
            if (step.counts && report(step)) node.append(element("small", report(step)));
            list.append(node);
        }
        return list;
    }
    function clock(ms) {
        const el = element("span", duration(ms));
        if (Number.isFinite(ms)) el.dataset.elapsed = ms;
        return el;
    }
    function source(task) {
        return [sources[task.source], task.user].filter(Boolean).join(" · ");
    }
    function cancelButton(node, task) {
        if (!root.dataset.cancel || !task.cancellable || !["running", "queued"].includes(task.state)) return;
        const button = element("button", t("取消", "Cancel"), "tm-cancel");
        button.dataset.id = task.id;
        button.onclick = () => {
            const dialog = get("dialog");
            dialog.dataset.id = task.id;
            dialog.querySelector("p").textContent = title(task);
            dialog.returnValue = "";
            dialog.showModal();
        };
        node.append(button);
    }
    function current(task) {
        const panel = element("article", null, "tm-panel");
        const head = element("div", null, "tm-flex tm-top");
        head.append(element("h2", title(task)), state(task), element("small", source(task), "tm-grow"));
        head.append(clock(task.elapsed_ms));
        cancelButton(head, task);
        panel.append(head);
        if (!compact) panel.append(steps(task));
        const body = element("div", null, "tm-body");
        const work = element("div");
        const caption = element("div", null, "tm-flex");
        const known = Number.isFinite(task.progress);
        caption.append(element("b", describe(task.label) || t("處理中", "Working"), "tm-grow"),
            element("span", known ? Math.floor(task.progress) + "%" : "", "tm-percent"));
        const progress = element("progress");
        progress.max = 100;
        if (known) progress.value = task.progress;
        progress.setAttribute("aria-label", title(task) + " · " + caption.firstChild.textContent);
        work.append(caption, progress, element("small", amount(task)));
        const times = element("dl");
        function field(key, value) {
            const item = element("div");
            item.append(element("dt", key), element("dd", value));
            times.append(item);
        }
        if (!compact) field(t("排入時間", "Queued at"), stamp(task.added_at));
        field(t("開始執行", "Started"), stamp(task.started_at));
        if (!compact) field(t("排隊耗時", "Queue time"), duration(task.queue_ms));
        field(t("最後回報", "Last report"), stamp(task.updated_at));
        if (Number.isFinite(task.eta_ms)) field(t("預估剩餘", "Estimated remaining"), duration(task.eta_ms));
        body.append(work, times);
        panel.append(body);
        const note = report(task);
        if (note) panel.append(element("p", note, "tm-note"));
        return panel;
    }

    function summary(task, when) {
        const cell = element("div", null, "tm-grow");
        cell.append(element("b", title(task)), element("small", [stamp(when), source(task)].filter(Boolean).join(" · ")));
        return cell;
    }
    function queue(tasks) {
        const heading = t("等候佇列", "In queue");
        if (compact) {
            if (tasks.length) {
                get("#tm-active").append(element("p", heading + " (" + tasks.length + ") · " +
                    tasks.slice(0, 3).map(title).join(" / "), "tm-note"));
            }
            return;
        }
        const host = get("#tm-queue");
        host.replaceChildren(element("h2", heading + " · " + tasks.length));
        if (!tasks.length) host.append(element("small", t("目前沒有排隊中的任務", "No tasks waiting")));
        tasks.forEach((task, index) => {
            const row = element("div", null, "tm-flex tm-row");
            row.append(element("b", String(index + 1).padStart(2, "0"), "tm-index"),
                summary(task, task.added_at), t("等待", "Waiting"), clock(task.queue_ms));
            cancelButton(row, task);
            host.append(row);
        });
    }
    function finished(task) {
        const details = element("details");
        details.dataset.id = task.id;
        const row = element("summary", null, "tm-flex tm-row");
        row.append(summary(task, task.ended_at || task.updated_at), element("span", duration(task.elapsed_ms)), state(task));
        details.append(row);
        const when = [t("排入時間 ", "Queued ") + stamp(task.added_at), t("等待 ", "Waited ") + duration(task.queue_ms),
            t("開始執行 ", "Started ") + stamp(task.started_at), t("結束時間 ", "Ended ") + stamp(task.ended_at)];
        details.append(element("small", when.join(" · ")), steps(task));
        const summaryText = task.kind === "DailyMaintenance" ? "" : task.message;
        const last = task.state !== "done" && Number.isFinite(task.progress) ?
            t("最後進度 ", "Last progress ") + task.progress + "%" : "";
        const error = task.error && task.error.split(", ")
            .map((code) => aliasErrors[code] || coverageErrors[code] || code).join(", ");
        const note = [summaryText, last, amount(task), report(task), error].filter(Boolean).join(" · ");
        if (note) details.append(element("p", note, "tm-note"));
        return details;
    }
    // Compare like tasks only. A short scan and a full rebuild aren't comparable.
    function trend(tasks) {
        const host = get("#tm-trend");
        const groups = new Map();
        for (const task of tasks) {
            if (!Number.isFinite(task.elapsed_ms) || task.state !== "done") continue;
            const key = task.kind + "/" + task.action;
            if (!groups.has(key)) groups.set(key, []);
            groups.get(key).push(task);
        }
        host.replaceChildren(element("h2", t("完成耗時趨勢", "Duration trends")));
        if (!groups.size) host.append(element("small", t("任務完成後顯示耗時", "Available after a successful run")));
        for (const rows of groups.values()) {
            const recent = rows.slice(0, 14).reverse();
            const peak = Math.max(1, ...recent.map((task) => task.elapsed_ms));
            const row = element("div", null, "tm-flex tm-row");
            const bars = element("div", null, "tm-bars");
            for (const task of recent) {
                const bar = element("span");
                bar.style.height = Math.max(4, task.elapsed_ms / peak * 100) + "%";
                bar.title = stamp(task.ended_at) + " · " + duration(task.elapsed_ms);
                bars.append(bar);
            }
            row.append(element("b", title(rows[0]), "tm-grow"), bars,
                element("small", t("最近 ", "Last ") + recent.length + t(" 次", " runs")),
                element("span", duration(rows[0].elapsed_ms)));
            host.append(row);
        }
    }
    let fullHistory = null;
    let recentEntries = [];
    const signatures = new Map();
    function records(data, recent) {
        // An active poll omits persistent history. Merge recent completions with
        // the previous five rows until the next full response arrives.
        const ended = data.tasks.filter((row) => !["running", "queued", "stopping"].includes(row.state));
        const history = recent ? [...recentEntries, ...ended] : data.history;
        const unique = new Map(history.map((row) => [row.id, row]));
        const sorted = Array.from(unique.values()).sort((a, b) =>
            Date.parse(b.ended_at || b.updated_at) - Date.parse(a.ended_at || a.updated_at));
        recentEntries = sorted.slice(0, 5);
        function fill(host, heading, tasks, render) {
            const signature = JSON.stringify(tasks);
            if (signatures.get(host) === signature) return;
            signatures.set(host, signature);
            if (host.id === "tm-list") trend(tasks);
            const expanded = new Set(Array.from(host.querySelectorAll("details[open]"), (el) => el.dataset.id));
            host.replaceChildren(element("h2", heading));
            if (!tasks.length) host.append(element("small", t("尚無紀錄", "No records")));
            for (const task of tasks) {
                const item = render(task);
                if (expanded.has(task.id)) item.open = true;
                host.append(item);
            }
        }
        fill(get("#tm-recent"), t("最近結束", "Recently finished"), recentEntries, finished);
        if (!recent) {
            fullHistory = performance.now();
            fill(get("#tm-list"), t("執行歷史", "History"), sorted, finished);
        }
        fill(get("#tm-activity"), t("使用者活動", "Activity"), data.activities, (task) => {
            const row = element("div", null, "tm-flex tm-row");
            row.append(summary(task, task.added_at), element("span", task.message));
            return row;
        });
    }
    let activeTasks = [];
    function manualStatus(node) {
        const task = activeTasks.find((row) => row.id === node.dataset.taskId);
        if (!task) return false;
        node.textContent = [states[task.state], describe(task.label), amount(task)].filter(Boolean).join(" · ");
        return true;
    }
    function render(data, recent) {
        const active = get("#tm-active");
        const before = document.activeElement.closest("[data-id]");
        const running = data.tasks.filter((task) => ["running", "stopping"].includes(task.state));
        const waiting = data.tasks.filter((task) => task.state === "queued").reverse();
        active.replaceChildren(...running.map(current));
        if (!compact && !running.length) {
            active.append(element("p", t("目前沒有執行中的任務", "No tasks running"), "tm-panel tm-empty"));
        }
        queue(waiting);
        if (compact) {
            activeTasks = [...running, ...waiting];
            dashboard.querySelectorAll("[data-task-id]").forEach(manualStatus);
            dashboard.dispatchEvent(new CustomEvent("monitor-update", {detail: data}));
        } else {
            const ongoing = [...running, ...waiting];
            if (recent && activeTasks.some((row) => !ongoing.some((next) => next.id === row.id))) fullHistory = null;
            activeTasks = ongoing;
            records(data, recent);
        }
        if (before && !before.isConnected) {
            const after = Array.from(root.querySelectorAll("[data-id]")).find((el) => el.dataset.id === before.dataset.id);
            if (after) (after.querySelector("summary") || after).focus({preventScroll: true});
        }
        return running.length + waiting.length;
    }
    const alert = get(".tm-alert");
    let timer, anchor, loading = false;
    async function refresh() {
        clearTimeout(timer);
        if (document.hidden || loading) return;
        loading = true;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 10000);
        let delay = 5000;
        try {
            const recent = !compact && fullHistory !== null &&
                performance.now() - fullHistory < (get("#tm-history").hidden ? 30000 : 5000);
            const url = new URL(root.dataset.url, document.baseURI);
            if (recent) url.searchParams.set("recent", "1");
            const response = await fetch(url, {cache: "no-store", signal: controller.signal});
            if (!response.ok || response.redirected) throw new Error();
            const data = await response.json();
            const busy = render(data, recent);
            alert.textContent = data.worker_alive === false ?
                t("背景服務未運行，請檢查伺服器。", "Task worker is offline. Check the server.") : "";
            anchor = data.worker_alive === false ? null : performance.now();
            delay = recent && fullHistory === null ? 0 : busy ? 1000 : 5000;
        } catch {
            alert.textContent = t("無法更新任務，顯示上次資料。正在重新連線…", "Update unavailable. Showing last report. Retrying…");
            if (!anchor && !compact && !get("#tm-active").children.length) get("#tm-active").textContent = "";
            anchor = null;
        } finally {
            clearTimeout(timeout);
            loading = false;
            if (!document.hidden) timer = setTimeout(refresh, delay);
        }
    }
    setInterval(() => {
        if (!anchor || document.hidden) return;
        const elapsed = performance.now() - anchor;
        for (const node of root.querySelectorAll("[data-elapsed]")) {
            node.textContent = duration(Number(node.dataset.elapsed) + elapsed);
        }
    }, 1000);
    if (!compact) {
        const buttons = root.querySelectorAll("nav button");
        buttons.forEach((button) => {
            button.onclick = () => {
                for (const tab of buttons) {
                    tab.setAttribute("aria-pressed", String(tab === button));
                    get("#" + tab.getAttribute("aria-controls")).hidden = tab !== button;
                }
                if (!get("#tm-history").hidden) {
                    fullHistory = null;
                    refresh();
                }
            };
        });
        const dialog = get("dialog");
        if (dialog) {
            dialog.onclose = async () => {
                if (dialog.returnValue !== "cancel") return;
                const feedback = get("#tm-feedback");
                try {
                    const response = await fetch(root.dataset.cancel, {
                        method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf},
                        body: JSON.stringify({"task_id": dialog.dataset.id})
                    });
                    if (!response.ok || response.redirected) throw new Error();
                    feedback.textContent = t("已送出取消請求，請確認最終狀態。", "Cancellation requested. Check final status.");
                } catch {
                    feedback.textContent = t("取消失敗，請確認任務狀態。", "Cancellation failed. Check task status.");
                }
                refresh();
            };
        }
    } else {
        dashboard.addEventListener("monitor-status", (event) => {
            if (!manualStatus(event.target)) refresh();
        });
    }
    document.addEventListener("visibilitychange", refresh);
    refresh();
})();
