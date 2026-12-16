(function initLibraryMaintenance() {
    "use strict";
    const root = document.getElementById("library-maintenance");
    if (!root) return;
    const t = (zh, en) => root.dataset.zh === "1" ? zh : en;
    const dialog = root.querySelector("dialog");
    const form = dialog.querySelector("form");
    const stale = t("資料或確認期限已變動，請重新掃描。", "Preview changed or expired. Scan again.");
    const labels = {
        books: t("在庫書籍", "Books"), pages: t("漫畫頁數", "Pages"),
        "missing_covers": t("缺少封面縮圖", "Missing covers"), "missing_pages": t("缺少內頁縮圖", "Missing pages"),
        "bad_sources": t("原始封面異常", "Invalid sources"), "bad_archives": t("漫畫檔案異常", "Invalid archives"),
        "cover_rows": t("失聯封面紀錄", "Stale cover rows"), "cover_files": t("失聯封面檔", "Stale cover files"),
        "content_books": t("失聯漫畫", "Stale books"), "content_files": t("失聯內頁檔", "Stale page files"),
        library: t("在庫書籍", "Books"), indexed: t("索引文件", "Indexed"),
        embedded: t("已有 AI 向量", "With AI vectors"), "vector_missing": t("缺少 AI 向量", "Missing AI vectors"),
        repaired: t("已補齊 AI 向量", "Repaired AI vectors"), missing: t("待新增", "Missing"),
        changed: t("待更新", "Changed"), stale: t("待移除", "Stale"), uploaded: t("已送出", "Uploaded"),
        "aliases_changed": t("待同步別名", "Pending aliases"), "aliases_updated": t("已更新別名", "Updated aliases"),
        bytes: t("檔案大小", "File size"), unknown: t("未確認，保留", "Unverified, kept"),
        generated: t("已處理", "Processed"), skipped: t("略過", "Skipped"), failed: t("失敗", "Failed"),
        removed: t("已移除", "Removed")
    };
    const aliasErrors = JSON.parse(root.dataset.aliasErrors || "{}");
    const errors = {
        changed: stale, empty: t("書庫為空，已停止。", "Empty library. Stopped."),
        library: t("請確認書庫位置和識別碼。", "Check library location and identity."),
        ownership: t("無法確認索引歸屬，請檢查書庫與索引設定。", "Check library and index ownership."),
        busy: t("索引仍在執行，請稍後再掃描。", "Index busy. Scan again later."),
        service: t("搜尋服務無法使用。", "Search service unavailable."),
        partial: t("部分項目失敗，請檢查來源和影像套件。", "Check source files and encoders.")
    };
    const size = (n) => (n / 1048576).toLocaleString([], {maximumFractionDigits: 2}) + " MiB";
    dialog.querySelector("[data-cancel]").onclick = () => dialog.close();

    root.querySelectorAll("[data-kind]").forEach((card) => {
        const status = card.querySelector("[data-status]");
        const list = card.querySelector("dl");
        const controls = card.querySelectorAll("[data-job]");
        const button = (action) => card.querySelector("[data-job=\"" + action + "\"]");
        const title = (action) => button(action) ? button(action).textContent : t("每日盤點", "Daily scan");
        let token, last, timer;
        let loading = false, refreshPending = false;
        function disable(busy) {
            for (const control of controls) {
                const noRepair = control.dataset.job === "repair" && !(last && last.vector_status === "missing" &&
                    last.vector_repairable > 0 && last.action === "scan" && !last.error);
                control.disabled = busy || noRepair || (control.hasAttribute("data-confirm") && !token);
            }
        }

        function draw(state) {
            card.dispatchEvent(new CustomEvent("library-status", {
                bubbles: true, detail: {taskId: state.task_id, running: state.running, last: state.last, coverage: state.coverage}
            }));
            token = state.token;
            last = state.last;
            disable(!!state.running);
            list.replaceChildren();
            list.hidden = true;
            status.textContent = "";
            if (state.running) {
                status.textContent = title(state.running) + " · ";
                const phase = document.createElement("span");
                phase.dataset.taskId = state.task_id || "";
                phase.textContent = t("確認狀態中…", "Checking status…");
                status.append(phase);
                phase.dispatchEvent(new CustomEvent("monitor-status", {bubbles: true}));
                timer = setTimeout(() => update(), 1500);
                return;
            }
            if (!last) return;
            let message = t("完成", "Finished");
            if (last.error) {
                message = aliasErrors[card.dataset.kind + "/" + last.error] || errors[last.error] ||
                    t("執行失敗，請檢查任務並重新掃描。", "Failed. Check tasks and rescan.");
            } else if (last.needs_confirmation) {
                message = token ? t("待確認移除範圍", "Review pending removals") :
                    t("有待確認的移除項目，請先掃描差異。", "Pending removals. Scan to review.");
            } else if (last.action !== "scan" && ["missing", "unavailable"].includes(last.vector_status)) {
                message = t("部分完成", "Partially completed");
            }
            if (last.vector_status === "disabled") message += t(" · AI 向量未啟用", " · AI vectors off");
            if (last.aliases_recoverable) message += t(" · 待完成別名核對", " · Alias check pending");
            if (last.vector_status === "unavailable") message += t(" · 無法讀取 AI 向量", " · AI vectors unavailable");
            if (last.vector_status === "missing" && last.vector_missing > 0 && !last.error) {
                message += t(" · 缺少 AI 向量 ", " · Missing AI vectors ") + last.vector_missing.toLocaleString();
                if (last.vector_missing > last.vector_repairable) {
                    message += t(" · 書目有變更的文件請使用「檢視並同步」", " · Use Review and sync for changed documents");
                }
            }
            status.textContent = new Date(last.time).toLocaleString() + " · " + title(last.action) + " · " + message;
            for (const [key, label] of Object.entries(labels)) {
                if (typeof last[key] !== "number") continue;
                if (key === "embedded" && !["ok", "missing"].includes(last.vector_status)) continue;
                const group = document.createElement("div");
                const name = document.createElement("dt");
                const value = document.createElement("dd");
                name.textContent = label;
                value.textContent = key === "bytes" ? size(last[key]) : last[key].toLocaleString();
                group.append(name, value);
                list.append(group);
                list.hidden = false;
            }
            if (token) {
                timer = setTimeout(() => {
                    token = null;
                    disable(false);
                    status.textContent = stale;
                }, state.expires * 1000);
            }
        }

        async function update(payload) {
            loading = true;
            clearTimeout(timer);
            disable(true);
            const options = {cache: "no-store"};
            if (payload) {
                options.method = "POST";
                options.headers = {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf};
                options.body = JSON.stringify(payload);
            }
            try {
                const response = await fetch(card.dataset.url, options);
                if (!response.ok) throw new Error(String(response.status));
                draw(await response.json());
            } catch (error) {
                card.dispatchEvent(new CustomEvent("library-status", {bubbles: true}));
                token = null;
                disable(false);
                status.textContent = error.message === "409" ? stale : t("無法取得任務狀態，請重新整理。", "Status unavailable. Reload the page.");
            } finally {
                loading = false;
                if (refreshPending) {
                    refreshPending = false;
                    update();
                }
            }
        }

        function review(control) {
            const action = control.dataset.job;
            if (!control.hasAttribute("data-confirm") && action !== "migrate") {
                update({action});
                return;
            }
            form.reset();
            dialog.querySelector("h3").textContent = title(action);
            const impact = dialog.querySelector("[data-impact]");
            if (action === "repair") {
                impact.textContent = t("只為書目一致的在庫書籍補齊 ", "Repair only indexed books with unchanged metadata · ") +
                    last.vector_repairable.toLocaleString() +
                    t(" 筆 AI 向量。保留書目與未確認文件。", " AI vectors. Keep catalog data and unverified documents.");
            } else if (card.dataset.kind === "search") {
                const count = action === "rebuild" ? last.library : last.missing + last.changed;
                impact.textContent = (action === "rebuild" ? t("重新送出全部書籍 ", "Resubmit all books · ") :
                    t("新增及更新 ", "Add and update · ")) + count.toLocaleString() +
                    t(" 份，移除 ", ", remove · ") + last.stale.toLocaleString() +
                    t(" 份。保留未確認文件 ", ". Keep unverified · ") + last.unknown.toLocaleString() + t(" 份。", ".");
                if (last.aliases_changed > 0) {
                    impact.textContent += t(" 同步跨語別名 ", " Sync multilingual aliases · ") +
                        last.aliases_changed.toLocaleString() + t(" 筆。", ".");
                }
                if (last.aliases_recoverable) {
                    impact.textContent += t(" 核對上次別名更新的歸屬。", " Verify ownership of the previous alias update.");
                }
                if (last.vector_missing > 0) {
                    impact.textContent += t(" 一併補齊 AI 向量 ", " Also repair missing AI vectors · ") +
                        last.vector_missing.toLocaleString() + t(" 筆。", ".");
                }
            } else {
                impact.textContent = action === "migrate" ?
                    t("將舊版快取搬移到依書籍編號分組的目錄。", "Move legacy files into per-book directories.") :
                    t("移除失聯快取檔案 ", "Remove stale cache files · ") +
                (last.cover_files + last.content_files).toLocaleString() + " · " + size(last.bytes) +
                t("。另清除封面紀錄 ", ". Cover rows to remove · ") + last.cover_rows +
                t(" 筆。保留原書、來源不明檔案及個人紀錄。", ". Books, unverified files and user data are kept.");
            }
            // A background refresh must never swap the scope the admin reviewed.
            const reviewedToken = token;
            form.onsubmit = (event) => {
                event.preventDefault();
                dialog.close();
                if (control.disabled) return;
                if (control.hasAttribute("data-confirm") && token !== reviewedToken) {
                    status.textContent = stale;
                    return;
                }
                update({action, token, confirm: true});
            };
            dialog.showModal();
        }
        controls.forEach((control) => {
            control.onclick = () => review(control);
        });
        card.addEventListener("coverage-refresh", () => {
            // Let an in-flight submission finish before reading the daily result.
            if (loading) refreshPending = true;
            else update();
        });
        update();
    });
}());
