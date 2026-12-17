/* A profile selects the username only. Authentication is always a regular form POST. */
(function () {
    "use strict";

    const picker = document.getElementById("household-picker");
    const manual = document.getElementById("household-manual");
    const form = document.getElementById("household-form");
    const back = document.getElementById("household-back");
    const username = form.elements.username;
    const password = form.elements.password;
    let choice = manual;

    function showForm(button) {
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
        (username.readOnly ? password : username).focus();
    }

    function showPicker() {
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
    form.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !event.isComposing) {
            showPicker();
        }
    });

    const selected = buttons.find((button) => button.value === username.defaultValue);
    if (form.dataset.retry === "1" || (selected && selected !== manual)) {
        showForm(selected || manual);
    } else {
        form.hidden = true;
        picker.hidden = false;
    }
}());
