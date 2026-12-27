(function adminDashboard() {
    "use strict";
    const root = document.getElementById("admin-dashboard");
    const get = (selector) => root.querySelector(selector);
    const t = (zh, en) => root.dataset.zh === "1" ? zh : en;
    const element = (tag, value, cls) => {
        const node = document.createElement(tag);
        if (value !== null) node.textContent = value;
        if (cls) node.className = cls;
        return node;
    };
    const panels = Array.from(root.querySelectorAll("[data-panel]"));
    function navigate(event) {
        const active = panels.find((panel) => panel.dataset.panel === location.hash.slice(1)) || panels[0];
        for (const panel of panels) {
            panel.hidden = panel !== active;
            const link = get(".ad-nav a[href=\"#" + panel.dataset.panel + "\"]");
            if (panel === active) link.setAttribute("aria-current", "page");
            else link.removeAttribute("aria-current");
        }
        if (event) root.scrollIntoView({block: "start"});
    }
    navigate();
    window.addEventListener("hashchange", navigate);

    const phases = {
        database: t("備份與清理", "Backup & cleanup"), search: t("搜尋索引同步", "Index sync"),
        cache: t("縮圖快取清理", "Cache cleanup"), reconnect: t("重新連線", "Reconnect"),
        covers: t("封面補齊", "Covers"), pages: t("內頁補齊", "Pages"),
        coverage: t("縮圖驗證", "Verify thumbnails"),
        inventory: t("匯入盤點", "Inventory"), intake: t("新書驗收", "Intake"),
        creator_pixiv: t("Pixiv 補抓", "Pixiv"), creator_discovery: t("作者探索", "Creator discovery"),
        creator_banners: t("作者橫幅", "Banners"), creator_backdrops: t("全景背景", "Backdrops"),
        processing: t("處理進度", "Processing"), catalog: t("書庫異動", "Catalog changes"),
        series: t("系列封面", "Series"), retention: t("快照淘汰", "Retention")
    };
    let history = JSON.parse(root.dataset.history);
    let latest = history[history.length - 1];
    const automatic = root.dataset.auto === "1";
    const local = root.dataset.local === "1";
    const serverTime = Date.parse(root.dataset.now);
    const initialTime = Date.now();
    let now = new Date(serverTime);
    const pad = (n) => String(n).padStart(2, "0");
    const dateKey = (d) => [d.getFullYear(), pad(d.getMonth() + 1), pad(d.getDate())].join("-");
    const calendar = () => Array.from({length: 30}, (item, i) =>
        dateKey(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 29 + i)));
    let days = calendar();
    const duration = (s) => s < 1 ? Math.round(s * 1000) + t(" 毫秒", " ms") : Math.floor(s / 60) + ":" + pad(Math.floor(s % 60));
    const failed = (run, name) => run.errors.some((error) => error.split("/")[0] === name);
    const vectorResult = (run) => {
        if (run.vector_status === "disabled") return t("AI 向量未啟用", "AI vectors off");
        if (run.vector_status === "unavailable") return t("AI 向量無法讀取", "Vectors unavailable");
        const parts = [];
        if (Number.isFinite(run.repaired)) parts.push(t("補齊向量 ", "Repaired vectors ") + run.repaired);
        if (run.vector_missing) parts.push(t("缺少向量 ", "Missing vectors ") + run.vector_missing);
        return parts.join(" · ");
    };
    const aliasErrors = JSON.parse(get("[data-alias-errors]")?.dataset.aliasErrors || "{}");
    const coverageErrors = {
        "coverage/failed": t("縮圖驗證失敗", "Thumbnail verification failed"),
        "coverage/missing": t("仍有縮圖缺漏", "Missing thumbnails"),
        "coverage/source": t("縮圖來源異常", "Invalid thumbnail sources"),
        "coverage/changed": t("驗證期間書庫已變動", "Library changed during verification")
    };
    const errorText = (code) => coverageErrors[code] || aliasErrors[code] || code;
    const thumbnailCounts = (data, key) => {
        const total = data[key];
        const missing = data["missing_" + key];
        if (!Number.isSafeInteger(total) || !Number.isSafeInteger(missing) || missing < 0 || missing > total) return "";
        return (total - missing).toLocaleString() + " / " + total.toLocaleString();
    };
    const sourceErrors = (data, covers = true, pages = true) => [
        covers && data.bad_sources ? t("原始封面異常 ", "Invalid cover sources ") + data.bad_sources.toLocaleString() : "",
        pages && data.bad_archives ? t("漫畫檔案異常 ", "Invalid archives ") + data.bad_archives.toLocaleString() : ""
    ].filter(Boolean).join(" · ");
    const pendingAliases = (data) => [
        data.aliases_changed > 0 ? t("待同步別名 ", "Pending aliases ") + data.aliases_changed.toLocaleString() : "",
        data.aliases_recoverable ? t("待完成別名核對", "Alias check pending") : ""
    ].filter(Boolean).join(" · ");
    const aliasResult = (run) => [
        Number.isFinite(run.aliases_updated) ? t("已更新別名 ", "Updated aliases ") + run.aliases_updated.toLocaleString() : "",
        pendingAliases(run)
    ].filter(Boolean).join(" · ");
    function backupStatus(run) {
        if (!run) return "unknown";
        if (run.backup_status) return run.backup_status;
        if (run.backup) return "created";
        // Older reports stored an explicit null only after the database step succeeded.
        if (!run.running && run.backup === null && Number.isInteger(run.rows) &&
            !failed(run, "database") && run.steps.some((s) => s.name === "database")) return "verified_unchanged";
        return "unknown";
    }
    const backupLabels = {
        ["verified_unchanged"]: t("資料庫無變更", "Databases unchanged"),
        created: t("已建立快照", "Snapshot created"),
        skipped: t("未執行備份", "Backup skipped"),
        failed: t("備份失敗", "Backup failed"),
        unknown: t("無比對紀錄", "No comparison recorded")
    };
    function catalogSummary(run, detailed) {
        const c = run?.catalog_changes;
        if (!c || c.status === "baseline") return t("書庫異動待累積", "Awaiting comparison");
        if (c.status !== "ok") return t("無法比對書庫", "Comparison unavailable");
        const delta = t("新增 ", "Added ") + c.added + t(" · 移除 ", " · Removed ") + c.removed;
        if (!detailed) return delta;
        return [t("對照 ", "Compared with ") + c.since, delta, t("語言 ", "Languages ") + c.languages,
            t("標籤 ", "Tags ") + c.tags, t("格式、檔名或大小 ", "Format, name or size ") + c.sources].join(" · ");
    }
    function backupSummary() {
        const box = get("#ad-verification");
        box.replaceChildren();
        if (!local || !latest) return;
        let count = 0;
        const last = days.indexOf(latest.time.slice(0, 10));
        for (const run of history.slice().reverse()) {
            if (backupStatus(run) !== "verified_unchanged" || run.time.slice(0, 10) !== days[last - count]) break;
            count++;
        }
        const title = element("b", count > 1 ? t("連續 ", "") + count + t(" 天無變更", " unchanged days") :
            backupLabels[backupStatus(latest)]);
        const verified = history.slice().reverse().find((run) => run.backup_verified_at);
        box.append(title, element("small", verified ?
            t("最近完整驗證 ", "Last verified ") + verified.backup_verified_at :
            t("最近維護 ", "Last run ") + latest.time));
        if (latest.backup_previous_invalid) box.append(element("p", t("前次快照驗證失敗", "Previous verification failed")));
    }

    const result = (run, name) => {
        if (name === "coverage" && run.coverage) {
            return [t("封面 ", "Covers ") + thumbnailCounts(run.coverage, "covers"),
                t("內頁 ", "Pages ") + thumbnailCounts(run.coverage, "pages"),
                sourceErrors(run.coverage)].filter(Boolean).join(" · ");
        }
        if (name === "search" && run.errors.includes("search/vectors")) {
            return [vectorResult(run) || t("AI 向量需檢查", "Check AI vectors"), aliasResult(run)].filter(Boolean).join(" · ");
        }
        if (failed(run, name)) return t("失敗", "Failed");
        if (run.running && run.steps[run.steps.length - 1].name === name) return t("執行中", "Running");
        const status = {
            deferred: t("已延後", "Deferred"), cooldown: t("冷卻中", "Cooling down"),
            partial: t("部分異常", "Partial failure"), skipped: t("略過", "Skipped")
        }[run.phase_states?.[name]];
        if (status) return status;
        const values = {
            inventory: t("盤點 ", "Scanned ") + (run.inventory ?? "—"),
            intake: t("驗收 ", "Checked ") + (run.intake?.checked ?? "—"),
            processing: t("更新 ", "Updated ") + (run.processing?.updated ?? "—"),
            creator_pixiv: t("檢查 ", "Checked ") + (run.creator_pixiv?.checked ?? "—"),
            creator_discovery: t("完成", "Completed"),
            catalog: catalogSummary(run),
            database: backupLabels[backupStatus(run)] +
                (Number.isInteger(run.rows) ? t(" · 移除紀錄 ", " · Removed ") + run.rows : ""),
            search: [t("更新 ", "Updated ") + run.uploaded + t(" · 移除 ", " · Removed ") + run.index,
                aliasResult(run), vectorResult(run)].filter(Boolean).join(" · "),
            cache: t("移除檔案 ", "Removed ") + run.files,
            retention: t("淘汰快照 ", "Retired ") + run.retired
        };
        if (values[name]) return values[name];
        return Number.isInteger(run[name]) ? t("產生 ", "Generated ") + run[name] : t("完成", "Completed");
    };
    function runState(run) {
        if (!run) return "idle";
        if (run.errors.length) return "error";
        if (run.running) return "busy";
        return ["partial", "deferred"].includes(run.state) || run.unknown || run.backup_previous_invalid || run.backup_status === "failed" ||
            run.catalog_changes?.status === "unavailable" || run.aliases_changed > 0 || run.aliases_recoverable ||
            ["missing", "unavailable"].includes(run.vector_status) ? "warn" : "ok";
    }
    const labels = {
        idle: t("尚無紀錄", "No record"), ok: t("已完成", "Completed"), error: t("失敗", "Failed"),
        busy: t("執行中", "Running"), warn: t("需檢查", "Review")
    };
    function bars(host, dates, values, suffix) {
        const chart = element("div", null, "ad-bars");
        const ceiling = Math.max(1, ...values.map((item) => item.value || 0));
        values.forEach(({value, state}, i) => {
            const bar = element("i");
            bar.dataset.state = state;
            bar.style.height = (value ? Math.max(4, value / ceiling * 100) : 0) + "%";
            bar.title = dates[i] + " · " + (value === null ? labels.idle : value + suffix);
            chart.append(bar);
        });
        const axis = element("div", null, "ad-axis");
        axis.append(element("span", dates[0].slice(5)), element("span", ceiling + suffix + t(" 刻度上限", " scale")),
            element("span", dates[dates.length - 1].slice(5)));
        host.append(chart, axis);
    }
    function timeline() {
        const host = get("#ad-gantt");
        if (automatic && !latest) {
            host.append(element("small", t("首次維護後顯示各階段耗時。", "Durations appear after the first run.")));
            return;
        }
        if (!latest || !latest.steps.length) {
            host.append(element("p", latest ? t("執行中斷，請查看明細", "Interrupted. See history.") :
                t("尚無執行紀錄", "No recorded runs")));
            return;
        }
        const caption = element("div", null, "ad-axis");
        caption.append(element("span", latest.time), element("span", labels[runState(latest)] + " · " + duration(latest.duration)));
        host.append(caption);
        for (const step of latest.steps) {
            const row = element("div", null, "ad-step");
            const track = element("div");
            const bar = element("i");
            const total = Math.max(latest.duration, 0.001);
            bar.style.left = (100 * step.start / total) + "%";
            bar.style.width = (100 * step.duration / total) + "%";
            if (failed(latest, step.name)) bar.dataset.state = "error";
            track.append(bar);
            row.title = result(latest, step.name);
            row.append(element("span", phases[step.name]), track, element("small", duration(step.duration)));
            host.append(row);
        }
    }
    const metric = get("#ad-metric");
    const groups = [
        [t("索引", "Index"), ["search"]], [t("封面", "Covers"), ["covers", "series"]],
        [t("內頁", "Pages"), ["pages"]], [t("其他", "Other"), []]
    ];
    function variations(run) {
        if (!run || run.running || run.errors.length) return [];
        const notes = [];
        const prior = history.filter((r) => r.time < run.time && !r.running && !r.errors.length &&
            !["partial", "deferred"].includes(r.state)).slice(-7);
        const median = (field, step = false) => {
            const values = prior.map((r) => step ? r.steps.find((s) => s.name === field)?.duration : r[field])
                .filter(Number.isFinite).sort((a, b) => a - b);
            const half = Math.floor(values.length / 2);
            return values.length < 3 ? null : (values[half] + values[values.length - 1 - half]) / 2;
        };
        const typical = median("duration");
        if (typical > 0 && run.duration > 3 * typical) {
            notes.push(t("耗時為近期中位數的 ", "Duration vs median × ") +
                (run.duration / typical).toFixed(1) + t(" 倍", ""));
        }
        for (const step of run.steps) {
            const baseline = median(step.name, true);
            if (baseline !== null && step.duration > 3 * baseline && step.duration - baseline >= 15) {
                notes.push((phases[step.name] || step.name) + t("偏慢", " slow") + " · " + duration(step.duration));
            }
        }
        if (run.repeated_assets) notes.push(t("素材內容相同 ", "Identical assets ") + run.repeated_assets);
        for (const [key, label] of [["covers", t("產生封面", "Covers")], ["pages", t("產生內頁", "Pages")],
            ["creator_banners", phases.creator_banners], ["creator_backdrops", phases.creator_backdrops],
            ["uploaded", t("上傳索引", "Uploads")], ["index", t("移除索引", "Removals")]]) {
            if (run[key] >= Math.max(100, (run.library || 0) * 0.2, 3 * (median(key) || 0))) {
                notes.push(label + " " + run[key].toLocaleString());
            }
        }
        if (run.repaired && prior.slice(-2).length === 2 && prior.slice(-2).every((r) => r.repaired > 0)) {
            notes.push(t("連續三次修復向量", "Vector repairs in three consecutive successful runs"));
        }
        return notes;
    }
    function renderTrends() {
        const key = metric.value;
        const seconds = key === "duration";
        const runs = days.map((date) => history.find((r) => r.time.startsWith(date)));
        const values = runs.map((run) => {
            let value = run?.catalog_changes?.[key] ?? run?.[key];
            if (key === "library" || key === "app") {
                const bytes = run?.disk_free?.[key];
                value = Number.isFinite(bytes) ? bytes / (1024 ** 3) : null;
            }
            return {value: Number.isFinite(value) ? Math.round(value * 10) / 10 : null, state: runState(run)};
        });
        get("#ad-scale").textContent = metric.selectedOptions[0].textContent;
        get("#ad-trend").replaceChildren();
        bars(get("#ad-trend"), days, values, seconds ? t(" 秒", " s") : "");
        const host = get("#ad-week-chart");
        const legend = get("#ad-legend");
        host.replaceChildren();
        legend.replaceChildren();
        if (seconds) groups.forEach(([label]) => legend.append(element("span", label)));
        const week = values.slice(-7);
        const max = Math.max(1, ...week.map(({value}) => value || 0));
        const weekDays = days.slice(-7);
        for (const [i, {value, state}] of week.entries()) {
            const run = runs.slice(-7)[i];
            const button = element("button");
            button.type = "button";
            button.disabled = !run;
            const track = element("span", null, "ad-column");
            const bar = element("span", null, "ad-stack");
            bar.style.height = (value ? Math.max(2, value * 100 / max) : 0) + "%";
            if (seconds && run) {
                const totals = groups.map(() => 0);
                for (const step of run.steps) {
                    const index = groups.findIndex(([, names]) => names.includes(step.name));
                    totals[index < 0 ? 3 : index] += step.duration;
                }
                for (const total of totals) {
                    const segment = element("i");
                    segment.style.flexGrow = total;
                    bar.append(segment);
                }
            }
            const number = value === null ? "—" : value.toLocaleString();
            const date = weekDays[i];
            button.dataset.state = state;
            button.setAttribute("aria-label", [date, metric.selectedOptions[0].textContent, number, labels[state]].join(" · "));
            track.append(bar);
            button.append(element("span", number), track, element("span", date.slice(5).replace("-", "/")));
            button.onclick = () => {
                get("[data-show-runs]").click();
                const detail = get("#ad-log [data-date=\"" + date + "\"]");
                if (detail) {
                    detail.open = true;
                    detail.querySelector("summary").focus();
                    detail.scrollIntoView({block: "nearest"});
                }
            };
            host.append(button);
        }
        const highest = Math.max(...week.map((item) => item.value ?? -1));
        const peak = week.findIndex(({value}) => value === highest);
        const note = runs.slice(-7).reverse().find((r) => variations(r).length);
        get("#ad-peak").textContent = seconds && note ?
            note.time.slice(5, 10) + " · " + variations(note).join(" · ") :
            peak < 0 ? labels.idle : t("最高 ", "Peak ") + week[peak].value.toLocaleString() + " · " + weekDays[peak].slice(5);
    }
    metric.onchange = renderTrends;

    function showHistory() {
        const runs = days.map((day) => history.find((run) => run.time.startsWith(day)));
        for (const [i, run] of runs.entries()) {
            const day = element("i");
            day.dataset.state = runState(run);
            day.title = days[i] + " · " + labels[day.dataset.state];
            get(".ad-days").append(day);
        }
        const good = history.filter((run) => runState(run) === "ok").length;
        const issues = history.filter((run) => ["error", "warn"].includes(runState(run)) || variations(run).length).length;
        get(".ad-month small").textContent = history.length ?
            good + t(" 天完成 · ", " completed · ") + issues + t(" 天需檢查", " flagged") : labels.idle;
        renderTrends();
        if (!history.length) get("#ad-log").textContent = labels.idle;
        for (const run of history.slice().reverse()) {
            const log = element("details");
            log.dataset.date = run.time.slice(0, 10);
            log.open = run === latest;
            log.append(element("summary", run.time + " · " + labels[runState(run)] +
                (run.duration ? " · " + duration(run.duration) : "")));
            for (const step of run.steps) {
                const row = element("div");
                row.append(element("span", phases[step.name]), element("span", duration(step.duration)),
                    element("span", result(run, step.name)));
                log.append(row);
            }
            if (run.unknown) log.append(element("p", t("未確認，已保留 ", "Unverified, kept ") + run.unknown));
            if (run.catalog_changes) log.append(element("p", catalogSummary(run, true)));
            if (run.backup_previous_invalid) log.append(element("p", t("前次快照驗證失敗", "Previous verification failed")));
            if (run.backup_verified_at) log.append(element("p", t("快照驗證 ", "Snapshot verified ") + run.backup_verified_at));
            const anomaly = variations(run);
            if (anomaly.length) log.append(element("p", anomaly.join(" · "), "ad-variation"));
            if (run.errors.length) log.append(element("p", run.errors.map(errorText).join(", ")));
            get("#ad-log").append(log);
        }
        root.querySelectorAll("[data-show-runs]").forEach((button) => {
            button.onclick = () => get("#ad-runs").showModal();
        });
    }
    const health = get("#ad-health");
    timeline();
    showHistory();
    backupSummary();
    const meters = get(".ad-meters");
    const messages = new Map();
    const nameOf = (key) => get("[data-check=\"" + key + "\"]");
    const off = t("未啟用", "Off");
    const unknown = t("未掃描", "No scan");
    const unavailable = t("無法讀取", "Unavailable");
    const failedState = t("需處理", "Action required");
    const complete = t("檢查完成", "Checked");
    const enabled = t("已啟用", "Enabled");
    const incidents = new Map();
    const resolved = [];
    const stamp = (iso) => new Date(iso).toLocaleString([], {month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hour12: false});
    let lastEvents;
    function renderEvents() {
        const alerts = [];
        for (const [key, [state, text]] of messages) {
            if (state === "error" || state === "warn") {
                if (!incidents.has(key)) incidents.set(key, stamp(Date.now()));
                alerts.push([state, text, incidents.get(key)]);
            }
        }
        for (const key of incidents.keys()) {
            const state = messages.get(key)?.[0];
            if (!state || state === "ok") {
                if (state === "ok" || key === "search-service") {
                    resolved.unshift(["ok", (nameOf(key)?.dataset.label || key) + t("已恢復", " recovered"), stamp(Date.now())]);
                    if (resolved.length > 3) resolved.pop();
                }
                incidents.delete(key);
            }
        }
        const rows = alerts.concat(resolved);
        for (const run of history.slice().reverse()) {
            if (rows.length >= 3) break;
            const notes = variations(run);
            const state = runState(run);
            rows.push([notes.length ? "warn" : state, notes.length ? notes.join(" · ") :
                t("每日維護", "Maintenance ") + labels[state], run.time.slice(5, 16)]);
        }
        const key = JSON.stringify([alerts.length, rows]);
        if (key === lastEvents) return;
        lastEvents = key;
        get("#ad-alert-count").textContent = alerts.length ? alerts.length + t(" 項待處理", " open") : t("無待處理", "None open");
        const list = get("#ad-event-list");
        list.replaceChildren();
        for (const [state, text, time] of rows) {
            const item = element("div", text);
            item.dataset.state = state;
            item.append(element("small", time));
            list.append(item);
        }
    }

    function check(key, state, label, detail) {
        const item = nameOf(key);
        item.dataset.state = state;
        item.textContent = label;
        if (state === "off") messages.delete(key);
        else messages.set(key, [state, item.dataset.label + " · " + (detail || label)]);
        summarize();
    }
    function summarize() {
        const priority = ["error", "warn", "busy", "idle", "ok"];
        const entries = Array.from(messages.values());
        const level = priority.find((s) => entries.some(([status]) => s === status)) || "idle";
        health.dataset.state = level;
        root.dataset.problem = messages.get("auto")?.[0] === "error" ? "schedule" :
            ["search-service", "meili", "ollama"].some((k) => ["warn", "error"].includes(messages.get(k)?.[0])) ? "search" : "";
        get("#ad-health h2").textContent = {
            error: t("有異常需要處理", "Action required"), warn: t("有項目需要檢查", "Review needed"),
            busy: t("作業進行中", "In progress"), idle: t("等待檢查", "Awaiting checks"),
            ok: t("系統正常運作", "System operational")
        }[level];
        if (level === "warn" && root.dataset.problem === "search") {
            get("#ad-health h2").textContent = messages.has("search-service") ?
                t("搜尋已降級", "Search degraded") : t("搜尋服務需檢查", "Check search services");
        } else if (level === "error" && root.dataset.problem === "schedule") {
            get("#ad-health h2").textContent = t("每日維護未完整通過", "Daily maintenance needs attention");
        }
        get("#ad-health p").textContent = level === "ok" ?
            t("最近一次維護完成，未發現異常。", "Latest maintenance completed without issues.") :
            entries.filter(([s]) => s === level).map((entry) => entry[1]).join(" / ");
        renderEvents();
    }
    const manual = new Map();
    const taskStates = new Map();
    function checkManual(key, state) {
        const text = {
            queued: t("排隊中", "Queued"), running: labels.busy, stopping: t("正在取消", "Stopping")
        };
        check(key, "busy", text[taskStates.get(state.taskId)] || t("已受理", "Accepted"));
    }
    function checkSchedule() {
        const notes = variations(latest);
        if (notes.length) messages.set("variation", ["warn", t("維護波動 · ", "Maintenance spike · ") + notes.join(" · ")]);
        else messages.delete("variation");
        const changes = get("#ad-changes");
        changes.textContent = catalogSummary(latest, false);
        changes.title = catalogSummary(latest, true);
        const due = new Date(now);
        due.setHours(Number(root.dataset.start), 0, 0, 0);
        const limit = Math.min(1440, Number(root.dataset.duration)) * 60000;
        while (now - due < limit) due.setDate(due.getDate() - 1);
        const overdue = automatic && latest && !latest.running && latest.time.slice(0, 10) < dateKey(due);
        const autoState = !automatic ? "idle" : overdue ? "warn" : runState(latest);
        const issue = latest?.errors.map(errorText).join(" / ") ||
            (latest?.backup_previous_invalid && t("前次快照驗證失敗", "Previous verification failed")) ||
            (latest?.catalog_changes?.status === "unavailable" && catalogSummary(latest));
        check("auto", autoState, !automatic ? off : overdue ? t("紀錄逾期", "Overdue") :
            autoState === "ok" ? enabled : labels[autoState], automatic && !overdue && issue);
        for (const key of ["cache", "search"]) {
            const present = get("[data-kind=\"" + key + "\"]");
            if (!present || !present.querySelector("[data-job]")) {
                nameOf(key).textContent = off;
                if (key === "search") {
                    resetMeter("search", off);
                    vectorStatus({"vector_status": "disabled"});
                }
                continue;
            }
            const done = latest && latest.steps.some((step) => step.name === key) && !latest.running;
            const fault = latest && latest.errors.find((error) => error.split("/")[0] === key && error !== "search/vectors");
            check(key, fault ? "error" : done ? "ok" : "idle", fault ? failedState : done ? labels.ok : unknown,
                aliasErrors[fault]);
            if (key === "search") {
                if (done && !fault) {
                    const aliases = pendingAliases(latest);
                    if (aliases) check("search", "warn", aliases);
                    const stamp = latest.time.replace(" ", "T") + root.dataset.offset;
                    meter("search", latest.library, 0, stamp);
                    vectorStatus(latest, stamp);
                } else if (fault) {
                    resetMeter("search", unavailable);
                    vectorStatus({"vector_status": "unavailable"});
                } else if (!latest || !latest.running) {
                    vectorStatus({});
                }
            }
            if (manual.has(key)) libraryStatus(key, manual.get(key));
        }
    }
    checkSchedule();
    check("db", get(".ad-ring") ? "ok" : "error", get(".ad-ring") ? t("可讀取", "Readable") : unavailable);
    function superseded(key, last) {
        const lastStart = latest ? Date.parse(latest.time.replace(" ", "T") + root.dataset.offset) : 0;
        return latest && last && Date.parse(last.time) < lastStart &&
            latest.steps.some((step) => step.name === key);
    }
    function resetMeter(key, label) {
        const item = meters.querySelector("[data-meter=\"" + key + "\"]");
        item.style.removeProperty("--amount");
        item.dataset.state = "idle";
        item.querySelector("b").textContent = "—";
        item.querySelector("small").textContent = label;
    }
    function vectorStatus(data, timestamp) {
        const count = data.embedded;
        const missing = data.vector_missing;
        const disabled = root.dataset.ai === "0" || data.vector_status === "disabled";
        if (!disabled && ["ok", "missing"].includes(data.vector_status) &&
            Number.isFinite(count) && Number.isFinite(missing)) {
            if (count + missing === 0) {
                const empty = t("尚無已索引書籍", "No indexed books");
                resetMeter("vectors", empty);
                return check("vectors", "idle", empty);
            }
            meter("vectors", count + missing, missing, timestamp);
            return check("vectors", missing ? "warn" : "ok", missing ?
                t("缺少 ", "Missing ") + missing.toLocaleString() : complete);
        }
        const invalid = data.vector_status === "unavailable";
        const label = disabled ? off : invalid ? unavailable : unknown;
        resetMeter("vectors", label);
        check("vectors", disabled ? "off" : invalid ? "warn" : "idle", label);
    }
    function meter(key, total, missing, timestamp) {
        const item = meters.querySelector("[data-meter=\"" + key + "\"]");
        if (!Number.isFinite(total) || !total || !Number.isFinite(missing)) return resetMeter(key, unknown);
        const percent = (total - missing) / total * 100;
        item.dataset.state = missing ? "warn" : "ok";
        item.style.setProperty("--amount", percent + "%");
        item.querySelector("b").textContent = (missing && percent > 99.99 ? ">99.99" : +percent.toFixed(2)) + "%";
        item.querySelector("small").textContent = (total - missing).toLocaleString() + " / " + total.toLocaleString() +
            " · " + new Date(timestamp).toLocaleDateString();
    }
    function showCoverage(data) {
        const status = get("#ad-coverage");
        const details = [phases.coverage];
        const interrupted = t("驗證中斷", "Verification interrupted");
        const stale = t("資料已過期", "Out of date");
        const empty = t("尚未驗證", "Not verified");
        const valid = data && Number.isFinite(Date.parse(data.time)) &&
            thumbnailCounts(data, "covers") && thumbnailCounts(data, "pages");
        let level = "idle", label = empty;
        if (valid) {
            // Keep the same health scope as the scheduled generators.
            const covers = get("[data-kind=cache] [data-job=covers]");
            const pages = get("[data-kind=cache] [data-job=pages]");
            const errors = sourceErrors(data, covers, pages);
            const missing = (covers ? data.missing_covers : 0) + (pages ? data.missing_pages : 0);
            level = errors ? "error" : missing || data.stale || data.interrupted ? "warn" : "ok";
            label = errors ? t("來源異常", "Source error") : data.interrupted ? interrupted : data.stale ? stale :
                missing ? t("缺少 ", "Missing ") + missing.toLocaleString() : complete;
            if (data.interrupted) details.push(interrupted);
            if (data.stale) details.push(stale);
            if (data.interrupted || data.stale) details.push(t("上次紀錄", "Previous result"));
            details.push(data.source === "scheduled" ? t("每日排程", "Scheduled") : t("手動掃描", "Manual scan"),
                new Date(data.time).toLocaleString());
            if (errors) details.push(errors);
            if (missing) details.push(t("缺少 ", "Missing ") + missing.toLocaleString());
            for (const key of ["covers", "pages"]) {
                const broken = key === "covers" ? data.bad_sources : data.bad_archives;
                const item = get("[data-meter=\"" + key + "\"]");
                if (!(key === "covers" ? covers : pages)) {
                    resetMeter(key, off);
                } else if (broken) {
                    // An unreadable source makes the denominator incomplete.
                    resetMeter(key, t("已知 ", "Known ") + thumbnailCounts(data, key));
                    item.dataset.state = "error";
                } else if (!data[key]) {
                    resetMeter(key, t("無適用項目", "No applicable items"));
                } else {
                    meter(key, data[key], data["missing_" + key], data.time);
                    if (data.stale || data.interrupted) item.dataset.state = "warn";
                }
            }
        } else {
            if (data) {
                level = "warn";
                label = data.interrupted ? interrupted : unavailable;
            }
            details.push(label);
            resetMeter("covers", empty);
            resetMeter("pages", empty);
        }
        const text = details.join(" · ");
        status.dataset.state = level;
        if (status.textContent !== text) status.textContent = text;
        return {level, label};
    }
    function cacheStatus(state) {
        const last = state.last;
        // Older servers only exposed verification numbers on a manual scan.
        const legacy = typeof state.coverage === "undefined";
        const data = legacy && last && last.action === "scan" && !last.error ? last : state.coverage;
        const coverage = showCoverage(data);
        if (state.running) return checkManual("cache", state);
        const older = superseded("cache", last) || (data && last && Date.parse(last.time) < Date.parse(data.time));
        if (last && last.error && !older) return check("cache", "error", failedState);
        if (latest && failed(latest, "cache") && (!last || older)) return check("cache", "error", failedState);
        if (coverage.level === "error" || coverage.level === "warn") return check("cache", coverage.level, coverage.label);
        if (last && !older) {
            if (last.action === "scan" && (last.cover_files || last.content_files || last.cover_rows)) {
                return check("cache", "warn", t("待清理", "Cleanup"));
            }
            if (last.unknown) return check("cache", "warn", labels.warn);
        }
        if (!legacy || data) check("cache", coverage.level, coverage.label);
    }
    function libraryStatus(key, state) {
        if (!state) {
            if (key === "search") vectorStatus({"vector_status": "unavailable"});
            else showCoverage({});
            return check(key, "warn", unavailable);
        }
        if (key === "cache") return cacheStatus(state);
        if (state.running) return checkManual(key, state);
        const last = state.last;
        if (!last || superseded(key, last)) return;
        if (last.error) {
            if (key === "search") {
                resetMeter("search", unavailable);
                vectorStatus({"vector_status": "unavailable"});
            }
            return check(key, "error", failedState, aliasErrors[key + "/" + last.error]);
        }
        if (key === "search") {
            vectorStatus(last, last.time);
            const pending = last.missing + last.changed + last.stale;
            meter("search", last.library, last.missing + last.changed, last.time);
            const aliases = pendingAliases(last);
            if (pending || aliases) {
                return check(key, "warn", [pending ? t("待同步 ", "Pending ") + pending : "", aliases].filter(Boolean).join(" · "));
            }
        }
        check(key, last.unknown ? "warn" : "ok", last.unknown ? labels.warn : complete);
    }

    const open = get("#snapshot-open");
    const backup = get("#db-maintenance [data-job=\"backup\"]");
    const shortcut = get("[data-backup]");
    const snapshots = get("#ad-snapshots");
    let requestNumber = 0;
    async function loadSnapshots() {
        const current = ++requestNumber;
        try {
            const response = await fetch(open.dataset.url, {cache: "no-store"});
            if (!response.ok || response.redirected) throw new Error();
            const {snapshots: rows} = await response.json();
            if (current !== requestNumber) return;
            const count = element("div", null, "ad-total");
            const bytes = rows.reduce((sum, row) => sum + row.bytes, 0);
            const formatSize = (value) => value < 1048576 ? (value / 1024).toFixed(1) + " KiB" :
                (value / 1048576).toFixed(1) + " MiB";
            count.append(element("strong", rows.length), t(" 組快照", " snapshots"),
                element("small", formatSize(bytes)));
            snapshots.replaceChildren(count);
            const dates = days.slice(-7);
            const created = rows.map((row) => dateKey(new Date(row.created)));
            bars(snapshots, dates, dates.map((day) => ({
                value: created.filter((date) => date === day).length, state: "snap"
            })), t(" 組", " copies"));
            snapshots.append(element("small", rows.length ?
                t("最新快照　", "Latest snapshot  ") + new Date(rows[0].created).toLocaleString() : t("尚無備份", "No backups")));
            const newest = rows[0];
            if (newest?.valid === true && newest.creator_count) {
                const files = newest.creator_files;
                const scope = [];
                if (files.includes("creators.db") || files.includes("creators.v2.db")) scope.push(t("作者目錄", "Directory"));
                if (files.includes("creators.edits.db")) scope.push(t("人工設定與審核", "Edits and reviews"));
                if (files.includes("creators.discovery.db")) scope.push(t("探索", "Discovery"));
                if (files.includes("creators.pixiv.db")) scope.push("Pixiv");
                snapshots.append(element("small", scope.join(" · ") + "　" + formatSize(newest.creator_bytes)));
            }
            if (rows.some((row) => row.valid === false)) {
                check("snap", "error", failedState);
            } else if (!rows.length) {
                check("snap", "warn", t("尚無備份", "No backups"));
            } else if (rows[0].valid !== true) {
                check("snap", "warn", t("最新快照未驗證", "Latest unverified"));
            } else if (newest.creator_match === false) {
                check("snap", "warn", t("作者資料庫清單不符", "Creator databases differ"));
                snapshots.append(element("small", t("最新快照無法整組還原，請建立新備份。", "Create a new backup before restoring. The latest snapshot has a different scope.")));
            } else {
                const verified = rows.filter((row) => row.valid === true).length;
                check("snap", verified === rows.length ? "ok" : "warn",
                    verified + " / " + rows.length + t(" 組清單相符", " manifests match"));
            }
        } catch {
            if (current !== requestNumber) return;
            snapshots.textContent = unavailable;
            check("snap", "warn", unavailable);
        }
    }
    let previous = null;
    let received = false;
    root.addEventListener("library-status", (event) => {
        const key = event.target.dataset.kind;
        const state = event.detail;
        manual.set(key || "db", state);
        if (key) {
            libraryStatus(key, state);
        } else {
            shortcut.disabled = !state || !!state.running || !local;
            if (!state) check("db", "warn", unavailable);
            else if (state.running) checkManual("db", state);
            else if (state.last && state.last.error && !superseded("database", state.last)) check("db", "error", failedState);
            else if (get(".ad-ring")) check("db", "ok", t("可讀取", "Readable"));
            if (local && state) {
                if (received && previous !== (state.latest || null)) loadSnapshots();
                previous = state.latest || null;
                received = true;
            }
        }
    });
    if (local) {
        check("snap", "idle", t("讀取中", "Loading"));
        loadSnapshots();
    } else {
        nameOf("snap").textContent = off;
        snapshots.textContent = off;
    }
    const cache = get("#ad-search-cache");
    const warm = cache.querySelector("[data-action=warm]");
    const clear = cache.querySelector("[data-action=clear]");
    const feedback = cache.querySelector(".ad-cache-controls small");
    const warmLabels = {
        never: t("尚未預熱", "No warmup yet"), running: t("預熱中", "Warming up"),
        ok: t("預熱完成", "Warmup completed"), failed: t("預熱失敗", "Warmup failed"),
        disabled: t("預熱未啟用", "Warmup disabled")
    };
    let pending = false;
    function updateCache(data) {
        if (!data || pending) return;
        const status = data.enabled ? data.warm_status : "disabled";
        const finished = ["ok", "failed"].includes(status) && data.warm_at;
        const label = warmLabels[status] + (finished ? " · " + new Date(data.warm_at * 1000).toLocaleString() : "");
        if (nameOf("warmup").textContent !== label) {
            check("warmup", status === "failed" ? "warn" : status === "ok" ? "ok" : "off", label);
        }
        warm.disabled = status === "disabled" || status === "running";
        clear.disabled = !(data.hits + data.misses + data.vector_hits + data.vector_misses + data.size + data.vector_size);
        cache.querySelector("[data-latency]").textContent =
            Number.isFinite(data.avg_ms) ? data.avg_ms.toFixed(1) + " ms" : "—";
        for (const usage of cache.querySelectorAll("[data-usage]")) {
            const prefix = usage.dataset.usage === "vector" ? "vector_" : "";
            const size = data[prefix + "size"];
            const capacity = data[prefix + "capacity"];
            const hits = data[prefix + "hits"];
            const count = hits + data[prefix + "misses"];
            const meter = usage.querySelector("meter");
            meter.max = Math.max(1, capacity);
            meter.value = size;
            usage.querySelector("span").textContent = size.toLocaleString() + " / " + capacity.toLocaleString();
            usage.querySelector("small").textContent = count ?
                t("命中率 ", "Hit rate ") + (hits * 100 / count).toFixed(1) + "% · " +
                hits.toLocaleString() + " / " + count.toLocaleString() : t("尚無查詢", "No lookups yet");
        }
    }
    async function cacheAction(event) {
        const button = event.currentTarget;
        const disabled = [warm.disabled, clear.disabled];
        pending = warm.disabled = clear.disabled = true;
        feedback.textContent = t("處理中", "Working");
        try {
            const response = await fetch(cache.dataset.url, {
                method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": cache.dataset.csrf},
                body: JSON.stringify({action: button.dataset.action})
            });
            if (!response.ok || response.redirected) throw new Error();
            const data = await response.json();
            pending = false;
            updateCache(data);
            feedback.textContent = button === warm ? "" : t("已清除快取與統計", "Cache and counters cleared");
        } catch {
            pending = false;
            [warm.disabled, clear.disabled] = disabled;
            feedback.textContent = t("操作失敗，請稍後再試。", "Action failed. Try again later.");
        }
    }
    warm.onclick = clear.onclick = cacheAction;
    // Query availability is independent of the latest index scan and warmup result.
    function updateSearchService(data) {
        const notice = nameOf("search-service");
        if (!notice || !data) return;
        const builtIn = data.meili.state !== "closed";
        const state = builtIn ? data.meili.state : (root.dataset.ai === "1" ? data.ai.state : "closed");
        const fallback = builtIn ? t("暫用內建搜尋", "Using built-in search") :
            t("暫用關鍵字搜尋", "Using keyword search");
        const retry = {
            open: t("等待自動重試", "Waiting to retry"),
            ready: t("下次搜尋時重試", "Retry on next search"),
            "half_open": t("正在確認服務狀態", "Checking availability")
        }[state];
        const label = retry ? fallback + " · " + retry : "";
        if (notice.textContent === label) return;
        notice.hidden = !label;
        check("search-service", label ? "warn" : "off", label);
    }
    let workerOffline = false;
    root.addEventListener("monitor-update", (event) => {
        updateSearchService(event.detail.search_breakers);
        updateCache(event.detail.search_cache);
        taskStates.clear();
        for (const task of event.detail.tasks) taskStates.set(task.id, task.state);
        for (const [key, state] of manual) {
            if (state && state.running) checkManual(key, state);
        }
        const previousMinute = now.getMinutes();
        const changed = workerOffline !== (event.detail.worker_alive === false);
        workerOffline = event.detail.worker_alive === false;
        if (changed || workerOffline) {
            check("worker", workerOffline ? "error" : "ok", workerOffline ? t("未運行", "Offline") : t("運作中", "Running"));
        }
        const daily = event.detail.daily;
        if (!Array.isArray(daily)) return;
        now = new Date(serverTime + (Date.now() - initialTime));
        if (dateKey(now) === days[29] && JSON.stringify(history) === JSON.stringify(daily)) {
            if (changed || previousMinute !== now.getMinutes()) checkSchedule();
            return;
        }
        days = calendar();
        const previousRun = latest;
        history = daily;
        latest = history[history.length - 1];
        get("#ad-gantt").replaceChildren();
        timeline();
        backupSummary();
        if (get("#ad-runs").open) renderTrends();
        function redrawHistory() {
            for (const selector of [".ad-days", "#ad-log", "#ad-trend"]) get(selector).replaceChildren();
            showHistory();
        }
        // Avoid closing expanded runs or moving keyboard focus during live polling.
        const dialog = get("#ad-runs");
        if (dialog.open) dialog.onclose = redrawHistory;
        else redrawHistory();
        checkSchedule();
        if (local && latest && !latest.running && (!previousRun || previousRun.running || previousRun.time !== latest.time)) {
            get("[data-kind=\"cache\"]")?.dispatchEvent(new Event("coverage-refresh"));
        }
        if (local && latest && !latest.running && (previousRun?.running || latest.backup)) loadSnapshots();
    });
    const live = get(".ad-live");
    const diskSize = (bytes) => bytes < 1024 ** 4 ? (bytes / (1024 ** 3)).toFixed(1) + " GiB" :
        (bytes / (1024 ** 4)).toFixed(2) + " TiB";
    function showDisks(disks) {
        const host = get("#ad-disks");
        host.replaceChildren();
        const active = disks.filter((disk) => disk.state !== "disabled");
        let severity = "ok";
        for (const disk of active) {
            const group = element("div");
            const missing = disk.state === "missing";
            const state = missing ? "error" : disk.state;
            if (state === "error" || (state === "warn" && severity === "ok")) severity = state;
            group.dataset.state = state;
            const title = element("div", disk.name || (disk.kind === "app" ? t("應用程式", "App") : t("書庫", "Library")), "ad-axis");
            group.append(title);
            if (missing) {
                title.append(element("b", t("無法讀取磁碟或資料庫", "Volume or database unreadable")));
            } else {
                title.append(element("b", disk.used_pct + "%"));
                const meter = element("meter");
                meter.max = 100;
                meter.value = disk.used_pct;
                meter.setAttribute("aria-label", disk.name + t(" 已用空間", " used"));
                group.append(meter, element("small", t("可用 ", "Free ") + diskSize(disk.free) + " / " + diskSize(disk.total)));
            }
            host.append(group);
        }
        const label = active.some((disk) => disk.state === "missing") ? t("掛載或資料庫異常", "Storage unavailable") :
            severity === "ok" ? t("空間充足", "Healthy") : t("剩餘空間不足", "Low free space");
        check("disks", active.length ? severity : "idle", active.length ? label : labels.idle);
    }
    function displayHealth(data) {
        const stale = data.stale;
        const stampLabel = data.checked_at ? stamp(data.checked_at) : labels.idle;
        get("#ad-checked").textContent = stampLabel;
        const status = data.pending && !data.checked_at ? "busy" : stale ? "warn" : "ok";
        check("probe", status, stale ? t("資料逾期", "Outdated checks") : status === "busy" ? labels.busy : "");
        const names = {
            ok: t("正常", "Online"), warn: t("需檢查", "Review"), error: t("無法連線", "Unreachable"),
            idle: t("模型待命", "Model idle"), missing: t("找不到模型", "Model missing"),
            disabled: off, unknown: labels.idle
        };
        for (const key of ["app", "worker", "https", "meili", "ollama"]) {
            const raw = key === "worker" && workerOffline ? "error" : data.services[key];
            const degraded = ["meili", "ollama"].includes(key) && ["error", "missing"].includes(raw);
            const state = raw === "disabled" ? "off" : raw === "idle" ? "ok" :
                raw === "unknown" ? "idle" : degraded ? "warn" : raw;
            const label = key === "https" && raw === "error" ? t("連線或憑證異常", "TLS or connection error") :
                key === "ollama" && raw === "ok" ? t("已載入", "Loaded") : names[raw];
            check(key, state, label);
            nameOf(key).classList.toggle("ad-standby", raw === "idle");
        }
        const tls = data.tls;
        const renewal = {ok: t("檢查成功", "Check passed"), error: t("檢查失敗", "Check failed"),
            warn: t("檢查逾期", "Check overdue"), unknown: t("無法確認", "Unknown"), disabled: t("未設定", "Not configured")};
        const expiry = tls.expires_at ? t("到期 ", "Expires ") + stamp(tls.expires_at) : unavailable;
        const detail = expiry + t(" · 續簽檢查 ", " · Renewal check ") + renewal[tls.renewal] +
            (tls.renewal_at ? " " + stamp(tls.renewal_at) : "");
        get("#ad-tls p").textContent = detail;
        const daysLeft = tls.days === null ? unavailable : t("剩餘 ", "") + tls.days + t(" 天", " days left");
        const renewalFault = ["error", "warn", "unknown"].includes(tls.renewal);
        const tlsState = tls.renewal === "error" ? "error" : renewalFault ? "warn" : "off";
        check("tls", tlsState, data.services.https === "disabled" ? off : daysLeft, detail);
        showDisks(data.disks);
    }
    let timer;
    let fetching = false;
    async function refreshHealth() {
        clearTimeout(timer);
        if (document.hidden || panels[0].hidden || fetching) return;
        fetching = true;
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        let delay = 60000;
        try {
            const response = await fetch(live.dataset.url, {cache: "no-store", signal: controller.signal});
            if (!response.ok || response.redirected) throw new Error();
            const data = await response.json();
            displayHealth(data);
            if (data.pending) delay = 1500;
        } catch {
            check("probe", "warn", unavailable);
            get("#ad-checked").textContent = t("檢查失敗", "Check failed");
        } finally {
            fetching = false;
            clearTimeout(timeout);
            if (!document.hidden && !panels[0].hidden) timer = setTimeout(refreshHealth, delay);
        }
    }
    document.addEventListener("visibilitychange", refreshHealth);
    window.addEventListener("hashchange", refreshHealth);
    check("probe", "idle", t("等待檢查", "Awaiting checks"));
    refreshHealth();

    shortcut.onclick = () => {
        location.hash = "backups";
        backup.click();
    };
    get("[data-open-backups]").onclick = () => {
        if (open.hidden) location.hash = "backups";
        else open.click();
    };
})();
