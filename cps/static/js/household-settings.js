(function () {
    "use strict";

    const section = document.getElementById("pk-settings");
    if (!section) {
        return;
    }
    const {t, request, passkey, enroll, supported, explain} = window.householdAccess;
    const find = (id) => document.getElementById("pk-" + id);
    const editor = find("editor");
    const form = editor.querySelector("form");
    const warning = editor.querySelector("[role=status]");
    const feedback = section.querySelector("[role=status]");
    const timer = find("minutes");
    const toggle = find("toggle");
    let state;
    let submit;

    function edit(title, note, mode, action) {
        find("edit-heading").textContent = title;
        find("note").textContent = note;
        form.reset();
        for (const id of ["label", "new-pin", "repeat"]) {
            const input = find(id);
            input.disabled = mode !== (id === "label" ? "label" : "pin");
            input.parentElement.hidden = input.disabled;
        }
        find("label").value = mode === "label" ? note : "";
        find("note").hidden = mode === "label" || !note;
        submit = action;
        warning.textContent = "";
        editor.showModal();
    }

    editor.onclose = () => form.reset();
    find("cancel").onclick = () => editor.close();
    form.onsubmit = async (event) => {
        event.preventDefault();
        if (find("save").disabled) {
            return;
        }
        if (find("new-pin").value !== find("repeat").value) {
            warning.textContent = t("兩次 PIN 不相同，請再試一次。", "The PINs do not match.");
            return;
        }
        if (!find("label").disabled && !find("label").value.trim()) {
            warning.textContent = t("請輸入名稱。", "Enter a name.");
            return;
        }
        find("save").disabled = true;
        find("cancel").disabled = true;
        editor.oncancel = (e) => e.preventDefault();
        warning.textContent = "";
        try {
            if (submit !== forget && !state.recent && !await window.householdReauth()) {
                return;
            }
            await submit(find("label").value.trim());
            if (submit === forget) {
                return;
            }
            editor.close();
            await load();
            if (state.remembered) {
                window.dispatchEvent(new Event("household-settings"));
            }
        } catch (error) {
            if (error.name === "reauth_required") {
                state.recent = false;
                warning.textContent = t("驗證已過期，請再次確認。", "Verification expired. Confirm again.");
            } else {
                warning.textContent = explain(error);
            }
        } finally {
            find("save").disabled = false;
            find("cancel").disabled = false;
            editor.oncancel = null;
        }
    };

    function row(list, title, subtitle) {
        const item = document.createElement("div");
        item.className = "pk-row";
        const info = document.createElement("div");
        const label = document.createElement("strong");
        label.textContent = title;
        const note = document.createElement("p");
        note.textContent = subtitle;
        info.append(label, note);
        const buttons = document.createElement("div");
        buttons.className = "pk-actions";
        item.append(info, buttons);
        list.append(item);
        return (caption, open) => {
            const button = document.createElement("button");
            button.type = "button";
            button.textContent = caption;
            button.setAttribute("aria-label", caption + " " + title);
            button.onclick = () => open(caption);
            buttons.append(button);
        };
    }

    function timestamp(value) {
        return new Date(value * 1000).toLocaleString();
    }
    function render() {
        const keys = find("key-list");
        keys.replaceChildren();
        const count = state.keys.length;
        const active = count > 0 && !state.paused;
        toggle.setAttribute("aria-checked", String(active));
        toggle.disabled = !supported && !count;
        find("add").hidden = !supported || !active;
        document.querySelector("#pk-reauth [data-verify]").hidden = !supported || !active;
        const description = find("mode-description");
        if (!count) {
            description.textContent = supported ?
                t("開啟後，使用此裝置建立第一把通行密鑰。", "Turn on to create your first passkey on this device.") :
                t("此瀏覽器無法建立通行密鑰。", "This browser cannot create passkeys.");
        } else {
            description.textContent = active ?
                t("已啟用 " + count + " 把。關閉會暫停所有裝置的通行密鑰，並保留密鑰。",
                    "Active passkeys: " + count + ". Turn off to pause all passkeys without removing them.") :
                t("已暫停。重新開啟即可使用原有的 " + count + " 把通行密鑰。",
                    "Paused. Turn on to use your saved passkeys again.");
        }
        for (const key of state.keys) {
            const add = row(keys, key.label, key.last_used ?
                t("上次使用 ", "Last used ") + timestamp(key.last_used) : t("建立於 ", "Created ") + timestamp(key.created));
            add(t("重新命名", "Rename"), (title) => edit(title, key.label, "label",
                (label) => request("/keys", {action: "rename", id: key.id, label})));
            add(t("移除", "Remove"), () => edit(t("移除通行密鑰？", "Remove passkey?"), key.label, null,
                () => request("/keys", {action: "remove", id: key.id})));
        }
        find("pin").textContent = state.pin ? t("變更 PIN", "Change PIN") : t("設定 PIN", "Set PIN");
        find("disable").hidden = !state.pin;
        find("timer").hidden = !state.remembered || !state.pin;
        timer.value = String(state.minutes);
        find("temp").hidden = state.remembered;
        find("forget").hidden = !state.remembered;
        find("others").hidden = !state.devices.some((device) => !device.current);
        const devices = find("devices");
        devices.replaceChildren();
        for (const device of state.devices) {
            const pinStatus = device.signed_out ? t(" · 已登出，保留 PIN", " · Signed out, PIN enabled") :
                (device.quick ? t(" · 可用 PIN 登入", " · PIN enabled") : "");
            const add = row(devices, device.label + (device.current ? t(" · 目前裝置", " · This device") : "") + pinStatus,
                t("上次使用 ", "Last active ") + timestamp(device.last_seen));
            if (!device.current) {
                add(t("撤銷授權", "Revoke access"), () => revoke(device.id, device.label));
            }
        }
        find("options").hidden = false;
    }
    function revoke(id, name) {
        edit(t("登出並撤銷 PIN 登入授權？", "Sign out and revoke PIN access?"), name, null, () => request("/devices", {id}));
    }
    async function forget() {
        const result = await request("/forget", {});
        window.location.replace(result.url);
    }
    find("forget").onclick = () => edit(find("forget").textContent,
        t("下次須以密碼或通行密鑰登入。", "A password or passkey will be required next time."), null, forget);
    async function load() {
        try {
            state = await request("");
            render();
            feedback.textContent = "";
        } catch (error) {
            feedback.textContent = explain(error);
        }
    }

    toggle.onclick = async () => {
        toggle.disabled = true;
        feedback.textContent = "";
        try {
            if (state.keys.length) {
                if (!await window.householdReauth()) {
                    return;
                }
                await request("/passkey-mode", {enabled: Boolean(state.paused)});
            } else if (!await enroll()) {
                return;
            }
            await load();
        } catch (error) {
            feedback.textContent = explain(error);
        } finally {
            toggle.disabled = !supported && !state.keys.length;
        }
    };
    find("add").onclick = () => edit(find("add").textContent, "", "label", (label) => passkey("register", {label}));
    find("pin").onclick = () => edit(find("pin").textContent, t("輸入四位數字。", "Enter four digits."), "pin",
        () => request("/pin", {pin: find("new-pin").value}));
    find("disable").onclick = () => edit(t("停用 PIN？", "Disable PIN?"),
        t("所有裝置都將停用 PIN 登入與解鎖。", "Disables PIN sign-in and unlock on all devices."), null, () => request("/pin", {pin: null}));
    find("others").onclick = () => revoke("others", t("所有其他裝置", "All other devices"));
    timer.onchange = async () => {
        timer.disabled = true;
        try {
            await request("/minutes", {minutes: Number(timer.value)});
            state.minutes = Number(timer.value);
            window.dispatchEvent(new Event("household-settings"));
            feedback.textContent = t("已更新自動鎖定。", "Auto-lock updated.");
        } catch (error) {
            timer.value = String(state.minutes);
            feedback.textContent = explain(error);
        } finally {
            timer.disabled = false;
        }
    };
    load();
}());
