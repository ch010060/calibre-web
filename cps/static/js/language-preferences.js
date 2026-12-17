(function () {
    "use strict";
    const dialog = document.getElementById("language-badges-dialog");
    const open = document.getElementById("language-badges-open");
    const result = document.getElementById("language-badges-result");
    const switches = Array.from(dialog.querySelectorAll("[role=switch]"));
    const defaults = dialog.querySelector(".lg-default");
    const save = dialog.querySelector(".lg-save");
    const cancel = dialog.querySelector(".lg-close");
    const feedback = dialog.querySelector(".lg-feedback");
    const note = dialog.querySelector(".lg-note");
    let visit = 0;

    function ready(enabled) {
        [defaults, save].concat(switches).forEach((button) => {
            button.disabled = !enabled;
        });
    }

    function toggle(button, checked) {
        button.setAttribute("aria-checked", String(checked));
        dialog.querySelector(".book-language-flag[data-language=" + button.dataset.language + "]").hidden = !checked;
    }

    function count(value) {
        return value.toLocaleString() + dialog.dataset.unit;
    }

    async function request(options) {
        const response = await fetch(dialog.dataset.url, options);
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (String(data.account) !== dialog.dataset.account) throw new Error();
        return data;
    }

    open.addEventListener("click", async function () {
        const current = ++visit;
        result.textContent = "";
        feedback.textContent = dialog.dataset.loading;
        note.hidden = true;
        ready(false);
        switches.forEach((button) => {
            toggle(button, false);
            button.querySelector(".lg-count").textContent = "";
        });
        dialog.showModal();
        try {
            const data = await request();
            if (current !== visit) return;
            switches.forEach((button) => {
                const code = button.dataset.language;
                toggle(button, data.enabled.includes(code));
                button.querySelector(".lg-count").textContent = count(data.counts[code]);
            });
            note.querySelector(".lg-unset").textContent = count(data.counts.unset);
            note.hidden = false;
            feedback.textContent = "";
            ready(true);
        } catch (error) {
            if (current === visit) feedback.textContent = dialog.dataset.error;
        }
    });

    switches.forEach((button) => {
        button.addEventListener("click", () => toggle(button, button.getAttribute("aria-checked") !== "true"));
    });
    defaults.addEventListener("click", () => {
        switches.forEach((button) => toggle(button, button.dataset.language === "zh"));
    });
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", (event) => {
        if (cancel.disabled) event.preventDefault();
    });
    save.addEventListener("click", async function () {
        const enabled = switches.filter((button) => button.getAttribute("aria-checked") === "true")
            .map((button) => button.dataset.language);
        ready(false);
        cancel.disabled = true;
        try {
            await request({
                method: "POST",
                headers: {"Content-Type": "application/json", "X-CSRFToken": dialog.dataset.csrf},
                body: JSON.stringify({account: Number(dialog.dataset.account), enabled})
            });
            dialog.close();
            result.textContent = dialog.dataset.saved;
        } catch (error) {
            feedback.textContent = dialog.dataset.error;
            ready(true);
        } finally {
            cancel.disabled = false;
        }
    });
})();
