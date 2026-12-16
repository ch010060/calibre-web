(function initOrphanReview() {
    "use strict";
    const root = document.getElementById("orphan-review");
    if (!root) return;
    const maintenance = document.getElementById("library-maintenance");
    const t = (zh, en) => maintenance.dataset.zh === "1" ? zh : en;
    const status = root.querySelector("[role=status]");
    const list = root.querySelector("ul");
    const dialog = root.querySelector("dialog");
    const form = dialog.querySelector("form");
    let confirmation;
    const fail = t("資料已變動或無法驗證。請重新檢視項目。", "Changed or unavailable. Review the items again.");
    const index = t("搜尋索引", "Search document");
    const pages = t("內頁快取", "Page cache");

    function render(result) {
        list.replaceChildren();
        status.textContent = t("未確認項目 ", "Unverified items · ") + result.total +
            (result.total > result.items.length ? t("（顯示前 200 筆）", " (first 200)") : "");
        for (const item of result.items) {
            const row = document.createElement("li");
            const button = document.createElement("button");
            const parts = ["#" + item.book];
            if (item.cache) parts.push(item.cover ? t("封面 · 僅供檢視", "Cover · read only") : pages);
            if (item.index) parts.push(index);
            row.textContent = parts.join(" · ");
            if (!item.cover) {
                button.className = "ad-button";
                button.type = "button";
                button.textContent = t("檢視", "Review") + " #" + item.book;
                button.onclick = () => submit({action: "scan", book: item.book});
                row.append(button);
            }
            list.append(row);
        }
    }

    async function submit(payload) {
        const buttons = root.querySelectorAll("button:not(dialog button)");
        for (const b of buttons) b.disabled = true;
        status.textContent = t("處理中…", "Working…");
        try {
            const init = {method: "POST", headers: {"Content-Type": "application/json",
                "X-CSRFToken": maintenance.dataset.csrf}, body: JSON.stringify(payload)};
            let response = await fetch(root.dataset.url, init);
            if (!response.ok) throw new Error();
            let state = await response.json();
            while (state.running) {
                await new Promise((resolve) => setTimeout(resolve, 1000));
                response = await fetch(root.dataset.url, {cache: "no-store"});
                if (!response.ok) throw new Error();
                state = await response.json();
            }
            const result = state.last;
            if (result.action !== payload.action) throw new Error();
            if (result.error) {
                status.textContent = result.error === "unsupported" ?
                    t("此項目無法安全隔離。請保留並檢查來源。", "Cannot safely quarantine this item. Check the source.") :
                    payload.action === "quarantine" ? t("隔離未確認完成。請重新掃描並檢查封存目錄。", "Quarantine incomplete. Rescan and check the archive.") : fail;
            } else if (payload.action === "list") {
                render(result);
            } else if (result.book !== payload.book) {
                throw new Error();
            } else if (payload.action === "scan") {
                if (!state.token) throw new Error();
                const parts = ["#" + result.book];
                if (result.title) parts.push(result.title);
                if (result.cache) parts.push(pages + " " + result.pages + " · " + (result.size / 1048576).toFixed(2) + " MiB");
                if (result.index) parts.push(index + " × 1");
                confirmation = {action: "quarantine", book: result.book, token: state.token, confirm: true};
                dialog.querySelector("[data-summary]").textContent = parts.join(" · ");
                status.textContent = "";
                form.reset();
                dialog.showModal();
            } else {
                list.replaceChildren();
                status.textContent = t("已隔離，封存位置 ", "Quarantined at ") + result.location +
                    t("。請查看上方重新掃描結果。", ". Check scan results above.");
                for (const b of maintenance.querySelectorAll("[data-job=scan]")) b.click();
            }
        } catch {
            status.textContent = fail;
        } finally {
            for (const b of buttons) b.disabled = false;
        }
    }
    root.querySelector("[data-list]").onclick = () => submit({action: "list"});
    dialog.querySelector("[data-dismiss]").onclick = () => dialog.close();
    form.onsubmit = (event) => {
        event.preventDefault();
        dialog.close();
        submit(confirmation);
    };
}());
