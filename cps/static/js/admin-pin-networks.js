/* eslint-env es2021 */
(function () {
    "use strict";
    const form = document.getElementById("ad-pin-networks");
    if (!form || !window.householdAccess) return;
    const {request, t} = window.householdAccess;
    const field = form.elements.networks;
    const save = form.querySelector("button[type=submit]");
    const message = document.getElementById("ad-pin-message");
    const path = "/pin-networks";

    function report(state, text) {
        message.dataset.state = state;
        message.textContent = text;
    }

    async function load() {
        if (location.hash !== "#accounts") return;
        window.removeEventListener("hashchange", load);
        try {
            const {networks} = await request(path);
            field.value = networks.join("\n");
            field.disabled = false;
            if (!networks.length) report("idle", t("已停用 PIN 登入。", "PIN sign-in disabled."));
        } catch {
            report("error", t("無法讀取網段，請重新整理頁面。", "Could not load networks. Reload the page."));
        }
    }
    window.addEventListener("hashchange", load);
    load();

    field.oninput = () => {
        field.removeAttribute("aria-invalid");
        message.textContent = "";
        save.disabled = false;
    };
    form.onsubmit = async (event) => {
        event.preventDefault();
        if (save.disabled) return;
        // Only a genuinely blank field should turn off PIN sign-in.
        const networks = field.value.split("\n").filter((line) => line.trim())
            .flatMap((line) => line.split(/[,，]/).map((entry) => entry.trim()));
        save.disabled = true;
        field.readOnly = true;
        report("busy", t("正在儲存網段…", "Saving networks…"));
        try {
            const result = await request(path, {networks}).catch(async (error) => {
                if (error.name !== "reauth_required") throw error;
                if (!await window.householdReauth()) throw error;
                return request(path, {networks});
            });
            field.value = result.networks.join("\n");
            report("ok", result.networks.length ? t("已儲存允許的網段。", "Allowed networks saved.") :
                t("已停用 PIN 登入。", "PIN sign-in disabled."));
        } catch (error) {
            save.disabled = false;
            if (error.name === "invalid") {
                field.setAttribute("aria-invalid", "true");
                report("error", t("請檢查私有網段的起始位址與 CIDR 前綴長度。", "Check the private network addresses and CIDR prefix lengths."));
                field.focus();
            } else if (error.name === "reauth_required") {
                report("warn", t("尚未儲存，請重新驗證身分。", "Not saved. Verify your identity to continue."));
            } else {
                report("error", t("無法確認儲存結果，請重新整理頁面。", "Could not confirm changes. Reload the page."));
            }
        } finally {
            field.readOnly = false;
        }
    };
}());
