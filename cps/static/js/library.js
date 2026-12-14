/* global hydrateDeferredTemplate, hydrateDeferredImages */
(function () {
    "use strict";
    const toolbar = document.querySelector(".library-toolbar");
    if (!toolbar) return;

    const sort = toolbar.querySelector(".library-sort");
    if (sort) {
        const summary = sort.querySelector("summary");
        const options = sort.querySelector(".library-options");
        const fitMenu = () => {
            if (!sort.open) return;
            const rect = summary.getBoundingClientRect();
            const left = Math.min(rect.left, window.innerWidth - options.offsetWidth - 12);
            options.style.left = Math.max(12, left) - rect.left + "px";
            options.style.maxHeight = Math.max(96, window.innerHeight - rect.bottom - 22) + "px";
        };
        sort.addEventListener("toggle", fitMenu);
        window.addEventListener("resize", fitMenu);
        document.addEventListener("click", (event) => {
            if (!sort.contains(event.target)) sort.open = false;
        });
        sort.addEventListener("focusout", (event) => {
            if (event.relatedTarget && !sort.contains(event.relatedTarget)) sort.open = false;
        });
        sort.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && sort.open) {
                event.preventDefault();
                sort.open = false;
                summary.focus();
            }
        });
    }

    const buttons = toolbar.querySelectorAll(".library-view button");
    const grid = document.getElementById("row-grid");
    const list = document.getElementById("row-list");
    buttons.forEach((button) => {
        button.addEventListener("click", () => {
            const showList = button.id === "list-button";
            if (showList) {
                hydrateDeferredTemplate(list);
                hydrateDeferredImages(list);
            }
            grid.hidden = showList;
            list.hidden = !showList;
            // Rotation or a sidebar change can resize the grid while it is hidden.
            if (!showList) {
                const isotope = $(grid).data("isotope");
                if (isotope) isotope.layout();
            }
            buttons.forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
        });
    });

    const dialog = document.getElementById("library-jump-dialog");
    if (!dialog) return;
    const form = dialog.querySelector("form");
    const input = form.querySelector("input");
    document.querySelectorAll(".library-jump").forEach((button) => {
        button.addEventListener("click", () => {
            form.reset();
            dialog.showModal();
            input.select();
        });
    });
    form.querySelector("button[type=button]").addEventListener("click", () => dialog.close());
    form.addEventListener("submit", (event) => {
        event.preventDefault();
        // The last-page link always has a numeric path segment, including on
        // the root page. Keep the server-generated prefix and query intact.
        const url = new URL(form.dataset.lastUrl, window.location.href);
        url.pathname = url.pathname.replace(/\d+\/?$/, String(input.valueAsNumber));
        dialog.close();
        if (input.valueAsNumber !== Number(input.defaultValue)) window.location.assign(url.href);
    });
}());
