/* eslint-env es2021 */
(function () {
    "use strict";

    const {base, user, zh, canVerify} = document.currentScript.dataset;
    let csrf = document.currentScript.dataset.csrf;
    const t = (tw, en) => zh === "1" ? tw : en;
    const supported = window.isSecureContext && window.PublicKeyCredential && navigator.credentials;
    const panel = document.getElementById("pk-screen");
    const status = document.getElementById("pk-status");
    const messages = {
        NotAllowedError: t("驗證已取消或逾時，請重試或使用密碼。", "Cancelled or timed out. Try again or use your password."),
        InvalidStateError: t("已註冊此通行密鑰。", "This passkey is already registered."),
        "bad_pin": t("PIN 不正確，請重試。", "Incorrect PIN. Try again."),
        "pin_blocked": supported && canVerify === "1" ?
            t("PIN 已暫停，請使用通行密鑰或密碼。", "PIN paused. Use a passkey or password.") :
            t("PIN 已暫停，請使用帳號密碼解鎖。", "PIN paused. Use your password to unlock.")
    };
    function explain(error) {
        return messages[error.name] || t("驗證失敗，請檢查輸入或重新登入。", "Could not verify. Check your input or sign in again.");
    }
    function redirect(path) {
        const destination = new URL(path || "/", window.location.origin);
        window.location.replace(destination.origin === window.location.origin ? destination.href : "/");
    }
    async function request(path, payload, retry = true) {
        const response = await fetch(base + path, {
            method: payload ? "POST" : "GET",
            credentials: "same-origin", cache: "no-store", redirect: "error",
            headers: {"X-CSRFToken": csrf, "Content-Type": "application/json"},
            body: JSON.stringify(payload)
        });
        if (!panel && response.status === 423) {
            redirect(base + "/locked?next=" + encodeURIComponent(location.pathname + location.search + location.hash));
        }
        // The lock screen may have been left open beyond the CSRF lifetime.
        if (panel && retry && response.status === 400 && !(response.headers.get("Content-Type") || "").includes("application/json")) {
            const state = await request("/status", void 0, false);
            if (String(state.user_id) === user && state.csrf) {
                csrf = state.csrf;
                return request(path, payload, false);
            }
            location.reload();
        }
        const data = await response.json();
        if (!response.ok || data.error) {
            const error = new Error("Request failed");
            error.name = data.error;
            error.retryAfter = data.retry_after;
            throw error;
        }
        return data;
    }

    // Older WebKit lacks WebAuthn JSON helpers. Convert only binary fields.
    function decode(value) {
        return Uint8Array.from(atob(value.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
    }
    function encode(value) {
        return btoa(String.fromCharCode(...new Uint8Array(value))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    }
    function options(raw, create) {
        const parse = create ? "parseCreationOptionsFromJSON" : "parseRequestOptionsFromJSON";
        if (window.PublicKeyCredential[parse]) {
            return window.PublicKeyCredential[parse](raw);
        }
        raw.challenge = decode(raw.challenge);
        if (create) {
            raw.user.id = decode(raw.user.id);
        }
        (raw.allowCredentials || raw.excludeCredentials || []).forEach((entry) => {
            entry.id = decode(entry.id);
        });
        return raw;
    }
    function serialize(key) {
        if (key.toJSON) {
            return key.toJSON();
        }
        const response = {};
        ["clientDataJSON", "attestationObject", "authenticatorData", "signature", "userHandle"].forEach((field) => {
            if (key.response[field]) {
                response[field] = encode(key.response[field]);
            }
        });
        if (key.response.getTransports) {
            response.transports = key.response.getTransports();
        }
        return {id: key.id, type: key.type, rawId: encode(key.rawId), response,
            authenticatorAttachment: key.authenticatorAttachment, clientExtensionResults: key.getClientExtensionResults()};
    }
    async function passkey(purpose, details = {}) {
        const {username} = details;
        const create = purpose === "register";
        const raw = await request("/begin", {purpose, username});
        const key = await navigator.credentials[create ? "create" : "get"]({publicKey: options(raw, create)});
        return request("/finish", {purpose, ...details, credential: serialize(key)});
    }

    function login(form) {
        const account = document.getElementById("pk-account");
        const quick = document.getElementById("pk-quick");
        const remember = form.elements.remember_me;
        const direct = document.getElementById("pk-direct");
        if (quick) {
            const checkbox = document.getElementById("pk-remember");
            checkbox.onchange = () => {
                remember.checked = checkbox.checked;
            };
            remember.onchange = () => {
                checkbox.checked = remember.checked;
            };
            quick.hidden = false;
        }
        account.hidden = false;
        [account, direct].filter(Boolean).forEach((button) => {
            button.onclick = async () => {
                button.disabled = true;
                status.textContent = "";
                try {
                    const username = button === account && form.elements.username.readOnly && form.elements.username.value;
                    const result = await passkey("login", {
                        username: username || void 0, remember: remember.checked, next: form.elements.next.value
                    });
                    redirect(result.url);
                } catch (error) {
                    status.textContent = explain(error);
                } finally {
                    button.disabled = false;
                }
            };
        });
    }

    function verification(container, purpose, output, done) {
        const form = container.querySelector("form");
        const verify = container.querySelector("[data-verify]");
        verify.hidden = !supported || canVerify === "0";
        async function submit(action) {
            if (verify.disabled) {
                return;
            }
            output.textContent = "";
            verify.disabled = true;
            try {
                await action();
                done();
            } catch (error) {
                output.textContent = explain(error);
            } finally {
                form.reset();
                verify.disabled = false;
            }
        }
        verify.onclick = () => submit(() => passkey(purpose));
        form.onsubmit = (event) => {
            event.preventDefault();
            submit(() => request("/password", {password: form.elements.password.value}));
        };
    }

    function setupPad(input) {
        const pad = document.getElementById("pk-pad");
        const form = input.form;
        const feedback = form ? document.getElementById("pk-login-feedback") : status;
        const fallback = document.getElementById("pk-login-password");
        const account = document.getElementById("pk-account");
        const back = document.getElementById("household-back");
        const controls = pad.querySelectorAll(".pk-keys button");
        function pause(paused) {
            input.disabled = paused;
            controls.forEach((button) => {
                button.disabled = paused;
            });
        }
        function resume() {
            pause(false);
            if (input.offsetWidth && (document.activeElement === document.body || pad.contains(document.activeElement))) {
                input.focus();
            }
        }
        function failed(error) {
            input.value = "";
            if (error.name === "pin_blocked" || error.name === "unavailable") {
                pad.hidden = true;
                if (form) {
                    document.querySelector(".household-profile[data-pin]").removeAttribute("data-pin");
                    fallback.click();
                    status.textContent = error.name === "pin_blocked" ?
                        t("PIN 已暫停，請改用其他方式登入。", "PIN paused. Use another sign-in method.") :
                        t("此瀏覽器目前無法使用 PIN，請重新登入。", "PIN unavailable. Sign in again.");
                } else {
                    panel.querySelector("details").open = true;
                    status.textContent = explain(error);
                }
                return;
            }
            input.setAttribute("aria-invalid", "true");
            const seconds = error.retryAfter;
            if (Number.isInteger(seconds) && seconds > 0) {
                feedback.textContent = t("請於 " + seconds + " 秒後再試。", "Try again in " + seconds + " seconds.");
                setTimeout(() => {
                    feedback.textContent = "";
                    input.removeAttribute("aria-invalid");
                    resume();
                }, seconds * 1000);
            } else {
                feedback.textContent = explain(error);
                resume();
            }
        }
        async function enter(code) {
            if (input.disabled || !input.offsetWidth || (account && account.disabled)) {
                return;
            }
            input.removeAttribute("aria-invalid");
            feedback.textContent = "";
            input.value = code.replace(/[^0-9]/g, "").slice(0, 4);
            if (input.value.length !== 4) {
                return;
            }
            pause(true);
            try {
                if (form) {
                    account.disabled = fallback.disabled = back.disabled = true;
                    const result = await request("/pin-login", {
                        username: form.elements.username.value, pin: input.value, next: form.elements.next.value
                    });
                    redirect(result.url);
                } else {
                    await request("/unlock", {pin: input.value});
                    location.reload();
                }
            } catch (error) {
                if (form) {
                    account.disabled = fallback.disabled = back.disabled = false;
                }
                failed(error);
            }
        }
        pad.dataset.ready = "1";
        input.disabled = false;
        input.oninput = () => enter(input.value);
        pad.querySelectorAll("[data-digit]").forEach((button) => {
            button.onclick = () => enter(input.value + button.dataset.digit);
        });
        document.getElementById("pk-erase").onclick = () => enter(input.value.slice(0, -1));
        document.addEventListener("keydown", (event) => {
            if (event.target.tagName === "INPUT" || event.ctrlKey || event.altKey || event.metaKey || !input.offsetWidth) {
                return;
            }
            if (/^[0-9]$/.test(event.key) || event.key === "Backspace") {
                event.preventDefault();
                enter(event.key === "Backspace" ? input.value.slice(0, -1) : input.value + event.key);
            }
        });
    }

    if (supported && document.getElementById("pk-account")) {
        login(document.getElementById("household-form"));
    }
    const loginCode = document.getElementById("pk-login-code");
    if (loginCode) {
        setupPad(loginCode);
    }
    if (panel) {
        verification(panel, panel.dataset.purpose, status, () => location.reload());
        const input = document.getElementById("pk-code");
        if (input) {
            setupPad(input);
        }
    }

    const modal = document.getElementById("pk-reauth");
    if (modal) {
        const message = modal.querySelector("[role=status]");
        verification(modal, "reauth", message, () => modal.close("confirmed"));
        modal.querySelector("[data-cancel]").onclick = () => modal.close();
        window.householdReauth = () => new Promise((resolve) => {
            message.textContent = "";
            modal.returnValue = "";
            modal.onclose = () => {
                modal.querySelector("form").reset();
                resolve(modal.returnValue === "confirmed");
            };
            modal.showModal();
        });
        const form = document.querySelector("[data-pk-password]");
        if (form) {
            let confirmed = false;
            form.addEventListener("submit", async (event) => {
                if (!confirmed && form.elements.password && form.elements.password.value) {
                    event.preventDefault();
                    if (await window.householdReauth()) {
                        confirmed = true;
                        form.requestSubmit(event.submitter || void 0);
                        confirmed = false;
                    }
                }
            });
        }
    }

    async function enroll() {
        try {
            await passkey("register");
        } catch (error) {
            if (error.name !== "reauth_required") {
                throw error;
            }
            if (!await window.householdReauth()) {
                return false;
            }
            await passkey("register");
        }
        return true;
    }

    const hint = document.getElementById("pk-suggest");
    // Offer setup on the same browsers as account settings. The platform-only
    // registration request runs only after a tap, even if capability probes fail.
    if (hint && supported && typeof navigator.credentials.create === "function" && !document.getElementById("pk-settings")) {
        try {
            hint.hidden = sessionStorage.getItem(hint.dataset.account) === "later";
        } catch (error) {
            hint.hidden = false;
        }
        const enrollButton = hint.querySelector("[data-enroll]");
        enrollButton.onclick = async () => {
            const message = hint.querySelector("[role=status]");
            const buttons = hint.querySelectorAll("button");
            message.textContent = "";
            buttons.forEach((button) => {
                button.disabled = true;
            });
            try {
                if (await enroll()) {
                    modal.querySelector("[data-verify]").hidden = false;
                    hint.querySelector(".pk-actions").hidden = true;
                    message.textContent = t("已啟用通行密鑰。", "Passkey created.");
                    setTimeout(() => {
                        hint.hidden = true;
                    }, 3000);
                }
            } catch (error) {
                message.textContent = explain(error);
            } finally {
                buttons.forEach((button) => {
                    button.disabled = false;
                });
            }
        };
        hint.querySelector("[data-later]").onclick = () => {
            hint.hidden = true;
            try {
                sessionStorage.setItem(hint.dataset.account, "later");
            } catch (error) {
                // The prompt is still hidden for this page in private mode.
            }
        };
        hint.querySelector("[data-dismiss]").onclick = async () => {
            try {
                await request("/dismiss", {});
                hint.hidden = true;
            } catch (error) {
                hint.querySelector("[role=status]").textContent = explain(error);
            }
        };
    }
    if (modal) {
        window.householdAccess = {request, passkey, enroll, supported, t, explain};
    }
}());
