(function maintenanceCenter() {
    "use strict";
    const root = document.getElementById("daily-center");
    const dialog = root.querySelector("dialog");
    const admin = root.closest("#admin-dashboard").dataset;
    const get = (id) => root.querySelector("#dc-" + id);
    const t = (zh, en) => admin.zh === "1" ? zh : en;
    const node = (tag, value = null, cls) => {
        const el = document.createElement(tag);
        if (value !== null) el.textContent = value;
        if (cls) el.className = cls;
        return el;
    };
    const phases = {
        "wait_lock": t("等待鎖定", "Lock wait"), database: t("資料庫備份", "Backup"), inventory: t("匯入盤點", "Inventory"),
        search: t("搜尋同步", "Index sync"), cache: t("快取回收", "Cleanup"), covers: t("封面縮圖", "Covers"),
        pages: t("內頁縮圖", "Pages"), coverage: t("完整度檢查", "Coverage"), retention: t("備份保留", "Retention"),
        intake: t("新書驗收", "Intake"), processing: t("處理進度", "Processing"), catalog: t("書庫異動", "Catalog"),
        gallery: t("作品探索", "Book discovery"),
        "creator_inbox": t("追蹤新作", "Creator arrivals"),
        "creator_pixiv": "Pixiv", "creator_discovery": t("作者探索", "Discovery"), "creator_banners": t("作者橫幅", "Banners"),
        "creator_backdrops": t("全景背景", "Backdrops"), series: t("系列封面", "Series"), reconnect: t("重新連線", "Reconnect"),
        inference: t("標籤辨識", "Inference"), commit: t("寫入標籤", "Tag updates"),
        photos: t("頭像回收", "Photo cleanup"), discovery: t("探索與 OCR", "Discovery and OCR"),
        registration: t("自動建檔", "Registration"), merges: t("合併", "Merges"), sources: t("來源更新", "Sources"),
        uploaded: t("索引上傳", "Index uploads"), repaired: t("向量修補", "Vector repairs")
    };
    const states = {
        ok: t("已完成", "Completed"), unchanged: t("無異動", "Unchanged"), skipped: t("略過", "Skipped"),
        failed: t("失敗", "Failed"), deferred: t("延後", "Deferred"), interrupted: t("中斷", "Interrupted"),
        partial: t("部分異常", "Partial"), cooldown: t("冷卻中", "Cooldown"), running: t("執行中", "Running"),
        overdue: t("逾期", "Overdue"), disabled: t("未啟用", "Disabled"), pending: t("等待執行", "Pending"),
        unverified: t("起訖未記錄", "Not recorded"), paused: t("暫停中", "Paused")
    };
    const names = {daily: t("書庫維護", "Maintenance"), tags: t("AI 標籤", "AI tags"), retry: t("個別重試", "Retry")};
    const colors = {pages: "var(--gold)", coverage: "var(--green)", covers: "var(--blue)", search: "#b7a9f6",
        cache: "#7bc6ce", retention: "#b2ac8e", "creator_discovery": "#e6a288"};
    const seconds = (value) => Number.isFinite(value) ? value.toFixed(2) : "—";
    const pad = (n) => String(n).padStart(2, "0");
    const stamp = (run) => run.started.slice(0, 19).replace("T", " ");
    const state = (code) => states[code] || code || "—";
    const label = (key) => phases[key] || names[key] || key;
    const amount = (n, suffix = "") => Number.isFinite(n) ? n.toLocaleString() + suffix : "—";
    const successful = (r) => ["ok", "unchanged", "cooldown"].includes(r.state);
    let data, daily, records, selectedPhase, days = 7, slowOnly = false, pending = false, timer;
    const selected = () => records?.[get("run").selectedIndex - 1];
    function status(job, latest) {
        const pill = get(job);
        const code = data.schedule[job] === "unverified" && latest && stamp(latest).startsWith(admin.now.slice(0, 10)) ?
            latest.state : data.schedule[job];
        pill.textContent = state(code);
        pill.dataset.state = ["ok", "unchanged"].includes(code) ? "ok" : ["failed", "interrupted"].includes(code) ?
            "error" : ["overdue", "partial", "deferred"].includes(code) ? "warn" : code === "running" ? "busy" : "idle";
    }

    function attempts() {
        // A legacy daily rollup duplicates the last journal attempt for that date.
        const history = data.daily || JSON.parse(admin.history);
        const seen = new Set(data.maintenance.daily.map((r) => r.id));
        const recorded = new Set(data.maintenance.daily.map((r) => stamp(r).slice(0, 10)));
        const legacy = history.filter((r) => !seen.has(r.attempt) && !(
            (r.running || r.errors.includes("interrupted")) && recorded.has(r.time.slice(0, 10))
        )).map((r) => ({
            job: "daily", id: r.time, counts: r, started: r.time, duration: r.duration, steps: r.steps,
            state: r.state || (r.running ? "running" : r.errors.length ? "failed" : "ok")
        }));
        const previous = selected() === daily?.[0] ? null : selected()?.id;
        records = legacy.concat(data.maintenance.daily, data.maintenance.tags, data.maintenance.retry)
            .sort((a, b) => stamp(b).localeCompare(stamp(a)) || b.started.localeCompare(a.started));
        daily = records.filter((r) => r.job === "daily");
        const menu = get("run");
        menu.replaceChildren();
        const first = node("option", t("執行歷史", "Attempt history") + " · " + records.length);
        first.disabled = true;
        menu.append(first);
        for (const run of records) {
            const option = node("option", [stamp(run), names[run.job], label(run.phase), state(run.state)].filter(Boolean).join(" · "));
            menu.append(option);
        }
        menu.selectedIndex = 1 + records.findIndex((r) => r.id === (previous || daily[0]?.id || records[0]?.id));
        if (!menu.selectedIndex && records.length) menu.selectedIndex = 1;
        menu.disabled = !records.length;
    }

    function summary() {
        const latest = daily[0], tags = data.maintenance.tags[0];
        const counts = latest?.counts || {};
        status("daily", latest);
        status("tags", tags);
        get("hour").textContent = pad(data.controls.hour) + ":00";
        get("time").textContent = seconds(latest?.duration) + t(" 秒", " s");
        get("images").textContent = amount(counts.covers + counts.pages, t(" 張", ""));
        get("images").title = t("封面 ", "Covers ") + amount(counts.covers) + t(" · 內頁 ", " · Pages ") + amount(counts.pages);
        get("vectors").textContent = amount(counts.repaired, t(" 筆", ""));
        get("inference").textContent = tags ? [stamp(tags), t("推論 ", "Inferred ") + amount(tags.counts.inferred),
            t("沿用 ", "Reused ") + amount(tags.counts.reused), t("寫入 ", "Written ") + amount(tags.counts.written)].join(" · ") : "";
        const strip = get("strip"), legend = get("legend");
        strip.replaceChildren();
        legend.replaceChildren();
        const steps = latest?.steps.filter((s) => s.duration > 0) || [];
        for (const step of steps) {
            const bar = swatch(step);
            bar.style.flexGrow = step.duration;
            strip.append(bar);
        }
        for (const step of steps.sort((a, b) => b.duration - a.duration).slice(0, 3)) {
            const item = node("span");
            item.append(swatch(step), label(step.name) + " " + share(step, latest));
            legend.append(item);
        }
    }

    function swatch(step) {
        const el = node("i");
        el.style.background = colors[step.name] || "#b6bdcf";
        return el;
    }
    function share(step, run) {
        return run.duration && Number.isFinite(step.duration) ? (100 * step.duration / run.duration).toFixed(1) + "%" : "—";
    }
    function sample(run, name) {
        return run.steps.find((s) => s.name === name)?.duration;
    }
    function median(run, name) {
        const values = records.filter((r) => r.job === run.job && stamp(r) < stamp(run) && successful(r))
            .slice(0, 7).map((r) => sample(r, name)).filter(Number.isFinite).sort((a, b) => a - b);
        const half = Math.floor(values.length / 2);
        return values.length < 3 ? null : (values[half] + values[values.length - 1 - half]) / 2;
    }
    function slow(step, base) {
        return base !== null && step.duration > base * 3 && step.duration - base >= 15;
    }
    function result(run, step) {
        const c = step.counts || run.counts;
        const code = step.state || run.counts.phase_states?.[step.name];
        if (code && !["ok", "unchanged"].includes(code)) return state(code);
        if (run.counts.errors?.some((s) => s.startsWith(step.name + "/"))) return states.failed;
        if (["pages", "covers", "series", "creator_banners", "creator_backdrops"].includes(step.name)) {
            return t("生成 ", "Generated ") + amount(c.generated ?? c.written ?? c[step.name]);
        }
        if (step.name === "search") return t("上傳 ", "Uploaded ") + amount(c.uploaded);
        if (step.name === "cache") return t("回收 ", "Removed ") + amount(c.files);
        if (step.name === "retention") return t("移除 ", "Retired ") + amount(c.retired);
        if (step.name === "intake") return t("檢查 ", "Checked ") + amount(c.checked ?? c.new);
        if (["creator_pixiv", "gallery", "commit"].includes(step.name)) return t("寫入 ", "Written ") + amount(c.written);
        if (step.name === "inference") return t("推論 ", "Inferred ") + amount(c.inferred);
        if (step.name === "database" && c.backup_status === "verified_unchanged") return states.unchanged;
        return state(code || "ok");
    }
    function table() {
        const run = selected();
        const rows = get("stages");
        rows.replaceChildren();
        const steps = run?.steps || [];
        const scored = steps.map((s) => ({...s, base: median(run, s.name)}));
        const delays = scored.filter((s) => slow(s, s.base));
        if (!steps.some((s) => s.name === selectedPhase)) {
            selectedPhase = delays[0]?.name || steps.slice().sort((a, b) => b.duration - a.duration)[0]?.name;
        }
        for (const b of root.querySelectorAll("[data-filter]")) {
            const only = b.dataset.filter === "slow";
            b.textContent = only ? t("偏慢 ", "Slow ") + delays.length : t("全部 ", "All ") + steps.length;
            b.setAttribute("aria-pressed", String(only === slowOnly));
        }
        for (const step of slowOnly ? delays : scored) {
            const row = node("tr");
            row.classList.toggle("dc-slow", slow(step, step.base));
            const head = node("th");
            head.scope = "row";
            const button = node("button");
            button.append(swatch(step), label(step.name));
            button.dataset.phase = step.name;
            button.title = t("檢視趨勢", "Show trend");
            head.append(button);
            const start = new Date(stamp(run).replace(" ", "T") + "Z").getTime();
            const time = new Date(start + ((step.start || 0) * 1000));
            const shareCell = node("td", null, "dc-mid");
            const track = node("span", null, "dc-bar");
            const fill = swatch(step);
            fill.style.width = share(step, run);
            track.append(fill);
            shareCell.append(track, share(step, run));
            const outcome = node("td", result(run, step));
            const retry = data.maintenance.retry.find((r) => r.parent === run.id && r.phase === step.name);
            if (retry) outcome.append(node("small", t("重試 · ", "Retry · ") + state(retry.state)));
            row.append(head, node("td", Number.isFinite(time.getTime()) ? time.toISOString().slice(11, 19) : "—", "dc-wide"), node("td", seconds(step.duration)),
                shareCell, node("td", seconds(step.base), "dc-wide"), node("td", step.base ? (step.duration / step.base).toFixed(2) + "×" : "—"),
                outcome);
            rows.append(row);
        }
        if (!rows.childElementCount) {
            const cell = node("td", slowOnly ? t("無偏慢階段", "No slow stages") : t("尚無紀錄", "No records yet"));
            cell.colSpan = 7;
            rows.insertRow().append(cell);
        }
        get("total").textContent = run ? t("合計 ", "Total ") + seconds(run.duration) + t(" 秒", " s") : "";
        chart();
    }
    function chart() {
        const run = selected(), plot = get("plot");
        plot.replaceChildren();
        get("phase").textContent = (label(selectedPhase) || "") + t("耗時", " duration");
        get("base").textContent = get("ratio").textContent = "";
        root.querySelectorAll("[data-range]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.range === days)));
        root.querySelectorAll("[data-phase]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.phase === selectedPhase)));
        if (!run || !selectedPhase) return;
        const base = median(run, selectedPhase);
        const dates = new Map();
        const from = Date.parse(run.started.slice(0, 10)) - ((days - 1) * 86400000);
        for (const r of records) {
            const date = r.started.slice(0, 10);
            if (r.job !== run.job || stamp(r) > stamp(run) || Date.parse(date) < from || dates.has(date)) continue;
            const value = sample(r, selectedPhase);
            if (Number.isFinite(value)) dates.set(date, value);
        }
        if (!dates.size) return;
        const values = Array.from(dates).reverse();
        const peak = Math.max(base || 0, ...dates.values(), 1);
        const y = (v) => 147 - (121 * v / peak);
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("viewBox", "0 0 400 178");
        svg.setAttribute("role", "img");
        svg.setAttribute("aria-label", values.map(([d, v]) => d + " " + seconds(v) + t(" 秒", " s")).join(", "));
        function draw(tag, attrs, value = null) {
            const part = document.createElementNS(svg.namespaceURI, tag);
            for (const [key, val] of Object.entries(attrs)) part.setAttribute(key, val);
            if (value !== null) part.textContent = value;
            svg.append(part);
            return part;
        }
        for (let n = 0; n <= 4; n++) {
            const h = y(peak * n / 4);
            draw("path", {d: "M36 " + h + "H375", stroke: "#454855", "stroke-dasharray": "3 5"});
            draw("text", {x: 27, y: h + 4, "text-anchor": "end"}, +(peak * n / 4).toFixed(1));
        }
        if (base !== null) draw("path", {d: "M36 " + y(base) + "H375", stroke: "var(--blue)", "stroke-dasharray": "5 4"});
        let prev;
        values.forEach(([date, value], i) => {
            const x = 38 + (337 * (Date.parse(date) - from) / ((days - 1) * 86400000));
            const h = y(value);
            if (prev && Date.parse(date) - prev.date === 86400000) {
                draw("line", {x1: prev.x, x2: x, y1: prev.h, y2: h, stroke: "var(--gold)", "stroke-width": 2.5});
            }
            const last = i === values.length - 1;
            if (last || (x < 335 && (i === 0 || x - prev.labelX >= 49))) {
                draw("text", {x, y: 171, "text-anchor": "middle"}, date.slice(5).replace("-", "/"));
                prev = {x, h, labelX: x, date: Date.parse(date)};
            } else {
                prev = {x, h, labelX: prev?.labelX || 0, date: Date.parse(date)};
            }
            const dot = draw("circle", {cx: x, cy: h, r: last ? 5 : 3, fill: "var(--gold)"});
            const title = document.createElementNS(svg.namespaceURI, "title");
            title.textContent = date + " · " + seconds(value) + t(" 秒", " s");
            dot.append(title);
            if (last) draw("text", {x, y: h - 12, "text-anchor": "end", fill: "var(--gold)"}, seconds(value));
        });
        plot.append(svg);
        get("base").textContent = t("中位數 ", "Median ") + seconds(base) + t(" 秒", " s") + " · " + values.length + t(" 天有紀錄", " recorded days");
        const value = sample(run, selectedPhase);
        get("ratio").textContent = base && Number.isFinite(value) ? (value / base).toFixed(2) + "×" : "—";
    }

    function events() {
        const host = get("events");
        host.replaceChildren();
        const add = (title, detail, tone) => {
            const item = node("div");
            item.dataset.state = tone;
            item.append(node("b", title), node("small", detail));
            host.append(item);
        };
        const run = selected();
        const reason = {reading: t("閱讀中", "Reading"), search: t("搜尋中", "Searching"), memory: t("記憶體不足", "Low memory"),
            cpu: t("CPU 忙碌", "High CPU load"), paused: states.paused, changed: t("書庫已變更", "Library changed"),
            time: t("超出時間限制", "Time limit"), "book_error": t("部分書籍處理失敗", "Book errors"),
            repeated: t("重複推論", "Repeated inference"), unavailable: t("暫停狀態無法讀取", "Pause status unavailable")};
        const detail = (entry) => [stamp(entry), reason[entry.reason] || label(entry.reason)].filter(Boolean).join(" · ");
        const tags = data.maintenance.tags[0];
        if (tags && tags !== run && !successful(tags)) add(names.tags + " · " + state(tags.state), detail(tags), "warn");
        if (run) {
            if (!successful(run)) add(names[run.job] + " · " + state(run.state), detail(run), "warn");
            for (const step of run.steps) {
                if (step.parts && Object.keys(step.parts).length) {
                    const parts = node("details");
                    parts.append(node("summary", label(step.name) + t("明細", " details")));
                    for (const [key, part] of Object.entries(step.parts)) {
                        const item = node("p", label(key));
                        if (key === "sources" && part.counts?.identity) {
                            add(label(key), t("身分待核對 ", "Identity review needed ") + amount(part.counts.identity), "warn");
                        }
                        item.append(node("span", state(part.state) + " · " + seconds(part.duration) + t(" 秒", " s")));
                        parts.append(item);
                    }
                    host.append(parts);
                }
                const typical = median(run, step.name);
                if (slow(step, typical)) {
                    add(label(step.name) + t("偏慢", " slow"),
                        t("比中位數多 ", "Above median by ") + seconds(step.duration - typical) + t(" 秒", " s") +
                        " · " + result(run, step), "warn");
                }
                if (["partial", "failed", "interrupted", "deferred", "cooldown"].includes(step.state)) {
                    add(label(step.name), state(step.state), "warn");
                }
            }
            const notes = {repeated: t("重複推論", "Repeated inference"), "repeated_assets": t("相同素材", "Identical artwork"),
                "recurrent_vector_repair": t("連續修補向量", "Repeated vector repairs")};
            for (const alert of run.alerts || []) {
                if (alert.startsWith("slow_")) continue;
                const key = alert.replace(/^spike_/, "");
                add(notes[alert] || label(key) + t("處理量突增", " volume spike"),
                    amount(run.counts[alert === "recurrent_vector_repair" ? "repaired" : key]), "warn");
            }
            const coverage = run.steps.find((s) => s.name === "coverage")?.counts || run.counts.coverage;
            if (coverage?.missing_covers === 0 && coverage.missing_pages === 0 && !coverage.bad_sources && !coverage.bad_archives) {
                add(t("完整度檢查通過", "Coverage verified"), t("封面 ", "Covers ") + amount(coverage.covers) +
                    t(" · 內頁 ", " · Pages ") + amount(coverage.pages), "ok");
            }
        }
        const retry = data.maintenance.retry[0];
        if (retry) {
            add(t("最近重試 · ", "Latest retry · ") + label(retry.phase), detail(retry) + " · " + state(retry.state),
                successful(retry) ? "ok" : "warn");
        }
        if (!data.maintenance.tags.length) {
            add(t("AI 標籤缺少時間紀錄", "No tagging run recorded"),
                t("05:30 為排程時間，實際起訖及耗時未知。", "05:30 is the scheduled time. Actual timing is unknown."), "busy");
        }
        if (!host.childElementCount) add(t("沒有其他事件", "No further events"), "", "idle");
    }

    function controls() {
        const c = data.controls;
        const paused = c.paused_until;
        get("pressure").textContent = [
            !c.enabled && states.disabled,
            paused && t("暫停至 ", "Paused until ") + paused.slice(0, 16).replace("T", " "),
            c.pressure && (c.pressure === "reading" ? t("優先閱讀", "Prioritizing reading") : t("優先搜尋", "Prioritizing search")),
            c.active && label(c.active) + " · " + states.running,
            c.blocked && t("暫不接受重試", "Retries on hold")
        ].filter(Boolean).join(" · ") || t("背景作業可執行", "Ready for background work");
        const retry = get("retries");
        retry.replaceChildren();
        for (const {phase, attempt} of c.retryable) {
            const button = node("button", t("重試 · ", "Retry · ") + label(phase));
            button.dataset.retry = phase;
            button.dataset.attempt = attempt;
            button.disabled = pending || c.blocked || !c.enabled;
            retry.append(button);
        }
        get("minutes").hidden = !!paused;
        get("pause").textContent = paused ? t("恢復背景作業", "Resume jobs") : t("暫停背景作業", "Pause jobs");
        get("pause").disabled = pending || !c.enabled;
    }

    async function update(action) {
        if (pending) return;
        pending = true;
        clearTimeout(timer);
        get("refresh").disabled = get("pause").disabled = true;
        root.querySelectorAll("[data-retry]").forEach((button) => {
            button.disabled = true;
        });
        const notice = get("notice");
        let message = "";
        let refreshed = false;
        try {
            if (action) {
                const res = await fetch(root.dataset.action, {
                    method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf},
                    body: JSON.stringify(action), redirect: "error"
                });
                if (res.ok) {
                    message = {retry: t("已受理個別重試", "Retry accepted"), pause: t("已暫停背景作業", "Background work paused"),
                        resume: t("已恢復背景作業", "Background work resumed")}[action.action];
                } else {
                    message = res.status === 409 ? t("狀態已變更，請重新確認。", "State changed. Please review.") :
                        res.status === 403 ? t("未能執行，請重新登入並確認權限。", "Action failed. Check sign-in and permissions.") :
                            t("操作未完成，請重新整理後再試。", "Action failed. Refresh to try again.");
                }
            }
            const res = await fetch(root.dataset.monitor + "?maintenance=1&recent=1", {cache: "no-store"});
            if (!res.ok) throw Error();
            data = await res.json();
            attempts();
            summary();
            table();
            events();
            refreshed = true;
            notice.textContent = message;
            if (!root.hidden && (data.controls.active || data.maintenance.tags[0]?.state === "running" ||
                (data.controls.retryable.length && (data.controls.pressure || data.controls.paused_until)) ||
                data.maintenance.daily[0]?.state === "running" || action?.action === "retry")) {
                timer = setTimeout(() => {
                    if (!document.hidden && !root.hidden && !dialog.open) update();
                }, 15000);
            }
        } catch {
            notice.textContent = message + t(" 無法更新狀態，請重新整理。", " Update failed. Refresh to check.");
        } finally {
            pending = false;
            get("refresh").disabled = false;
            if (refreshed) controls();
        }
    }

    let submission;
    root.addEventListener("click", (event) => {
        const b = event.target.closest("button");
        if (!b) return;
        if (b === get("refresh")) update();
        if (b === get("dense")) {
            const dense = root.classList.toggle("dc-dense");
            b.setAttribute("aria-pressed", String(dense));
            try {
                localStorage.setItem("maintenance-dense", dense ? "1" : "0");
            } catch { /* Private mode */ }
        }
        if (b.dataset.filter) {
            slowOnly = b.dataset.filter === "slow";
            table();
        }
        if (b.dataset.phase || b.dataset.range) {
            if (b.dataset.phase) selectedPhase = b.dataset.phase;
            if (b.dataset.range) days = +b.dataset.range;
            chart();
        }
        if (b.dataset.retry || b === get("pause")) {
            if (!data || pending) return;
            const c = data.controls;
            submission = b.dataset.retry ? {action: "retry", phase: b.dataset.retry, attempt: b.dataset.attempt} :
                c.paused_until ? {action: "resume", version: c.version} :
                    {action: "pause", version: c.version, minutes: +get("minutes").value};
            get("question").textContent = b.textContent;
            get("scope").textContent = b.dataset.retry ?
                t("只重試選定階段，不重跑整批維護。", "Retry only this stage, without restarting the entire job.") :
                (submission.minutes ? submission.minutes + t(" 分鐘。", " min. ") : "") + root.querySelector("#dc-pressure + p").textContent;
            dialog.returnValue = "";
            dialog.showModal();
        }
    });
    dialog.addEventListener("close", () => {
        if (dialog.returnValue === "confirm") update(submission);
        else navigateDaily();
    });
    get("run").onchange = () => {
        slowOnly = false;
        selectedPhase = null;
        table();
        events();
    };
    try {
        if (localStorage.getItem("maintenance-dense") === "1") get("dense").click();
    } catch { /* Private mode */ }
    function navigateDaily() {
        clearTimeout(timer);
        if (!root.hidden && !document.hidden && !dialog.open) update();
    }
    window.addEventListener("hashchange", navigateDaily);
    document.addEventListener("visibilitychange", navigateDaily);
    navigateDaily();
})();
