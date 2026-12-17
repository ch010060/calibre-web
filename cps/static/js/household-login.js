/* The server decides which profile, if any, can use PIN sign-in. */
(function () {
    "use strict";

    const picker = document.getElementById("household-picker");
    const manual = document.getElementById("household-manual");
    const form = document.getElementById("household-form");
    const back = document.getElementById("household-back");
    const username = form.elements.username;
    const password = form.elements.password;
    const pad = document.getElementById("pk-pad");
    const code = document.getElementById("pk-login-code");
    const fields = document.getElementById("household-password");
    const status = document.getElementById("pk-status");
    let choice = manual;

    function mode(usePin) {
        if (status) {
            status.textContent = "";
        }
        if (pad) {
            pad.hidden = !usePin;
            fields.hidden = fields.disabled = usePin;
            code.value = "";
            code.removeAttribute("aria-invalid");
            if (!code.disabled) {
                document.getElementById("pk-login-feedback").textContent = "";
            }
        }
        (usePin ? code : username.readOnly ? password : username).focus();
    }

    function showForm(button, retry) {
        choice = button;
        picker.hidden = true;
        form.hidden = false;
        back.hidden = false;
        if (username.value !== button.value) {
            password.value = "";
        }
        username.readOnly = button !== manual;
        username.value = button.value;
        username.tabIndex = username.readOnly ? -1 : 0;
        if (username.readOnly) {
            const avatar = button.querySelector(".household-avatar");
            form.querySelector(".household-identity").prepend(avatar.cloneNode(true));
        }
        form.classList.toggle("has-profile", username.readOnly);
        mode(Boolean(!retry && pad && pad.dataset.ready && button.hasAttribute("data-pin")));
    }

    function showPicker() {
        if (back.disabled) {
            return;
        }
        if (code) {
            code.value = "";
            pad.hidden = true;
        }
        if (status) {
            status.textContent = "";
        }
        form.hidden = true;
        picker.hidden = false;
        username.value = "";
        password.value = "";
        const avatar = form.querySelector(".household-avatar");
        if (avatar) {
            avatar.remove();
        }
        choice.focus();
    }

    // Keep the illustration underneath if a custom image is unavailable.
    document.querySelector(".household-login").addEventListener("error", (event) => {
        if (event.target.tagName === "IMG") {
            event.target.hidden = true;
        }
    }, true);
    picker.querySelectorAll("img").forEach((image) => {
        image.hidden = image.complete && !image.naturalWidth;
    });
    const buttons = Array.from(picker.querySelectorAll("button"));
    buttons.forEach((button) => button.addEventListener("click", () => showForm(button)));
    back.addEventListener("click", showPicker);
    if (pad) {
        document.getElementById("pk-login-password").onclick = () => mode(false);
        form.addEventListener("submit", (event) => {
            if (!pad.hidden) {
                event.preventDefault();
            }
        });
    }
    form.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !event.isComposing) {
            showPicker();
        }
    });

    const selected = buttons.find((button) => button.value === username.defaultValue);
    if (form.dataset.retry === "1" || (selected && selected !== manual)) {
        showForm(selected || manual, true);
    } else {
        form.hidden = true;
        picker.hidden = false;
    }
}());
