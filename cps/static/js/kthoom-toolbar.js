/* eslint-env es6 */
/* global getElem, settings, toggleReaderControls */
/* exported createReaderToolbar */

function createReaderToolbar() {
    "use strict";
    const toolbar = getElem("reader-toolbar");
    const nav = getElem("reader-navigation");
    const menu = getElem("reader-menu");
    const options = getElem("reader-menu-options");
    const backdrop = getElem("reader-menu-dismiss");
    const canvas = getElem("mainContent");
    const modes = toolbar.querySelectorAll("[data-mode]");
    const triggers = toolbar.querySelectorAll("[data-menu]");
    let opener = null;

    function choices(button) {
        return getElem("reader-choices-" + button.dataset.menu).content;
    }

    function sync() {
        modes.forEach((button) => {
            button.setAttribute("aria-pressed", String(Number(button.dataset.mode) === settings.pageDisplay));
        });
        triggers.forEach((button) => {
            const key = button.dataset.menu;
            const current = choices(button).querySelector(`[data-value="${settings[key]}"]`) ||
                choices(button).firstElementChild;
            const label = current.querySelector("span").textContent;
            button.setAttribute("aria-label", button.title + " " + label);
            button.querySelector("span").textContent = key === "rotateTimes" && !settings[key] ? button.title : label;
            button.querySelector("path").setAttribute("d", current.querySelector("path").getAttribute("d"));
        });
    }

    function close(restoreFocus = false) {
        if (!opener) return;
        const button = opener;
        opener = null;
        button.setAttribute("aria-expanded", "false");
        menu.hidden = backdrop.hidden = true;
        if (restoreFocus) button.focus({preventScroll: true});
        toggleReaderControls(true);
    }

    function open(button) {
        const same = opener === button;
        close();
        if (same) {
            canvas.focus({preventScroll: true});
            return;
        }
        opener = button;
        button.setAttribute("aria-expanded", "true");
        getElem("reader-menu-title").textContent = button.title;
        options.replaceChildren(choices(button).cloneNode(true));
        const selected = options.querySelector(`[data-value="${settings[button.dataset.menu]}"]`) ||
            options.firstElementChild;
        selected.setAttribute("aria-checked", "true");
        menu.hidden = backdrop.hidden = false;

        // Touch panels float above the seek rail. Keep the menu clear of
        // both panels and the title bar, even in a short landscape viewport.
        const bounds = nav.getBoundingClientRect();
        const trigger = button.getBoundingClientRect();
        const bottom = Math.min(bounds.top, toolbar.getBoundingClientRect().top) - 10;
        const top = getElem("titlebar").getBoundingClientRect().bottom;
        menu.style.maxHeight = Math.max(90, bottom - top - 8) + "px";
        menu.style.bottom = (bounds.bottom - bottom) + "px";
        const centre = trigger.left + (trigger.width / 2) - bounds.left;
        const left = Math.min(bounds.width - menu.offsetWidth - 12, centre - (menu.offsetWidth / 2));
        menu.style.left = Math.max(12, left) + "px";
        toggleReaderControls(true);
        selected.focus({preventScroll: true});
        menu.scrollTop = selected.offsetTop < menu.clientHeight ? 0 : selected.offsetTop;
    }

    function apply(name, value, keyboard) {
        // Reuse the settings handler for validation, persistence and redraw.
        const radio = document.querySelector(`#settings input[name="${name}"][value="${value}"]`);
        if (radio && !radio.checked) radio.click();
        if (!keyboard) canvas.focus({preventScroll: true});
        toggleReaderControls(true);
    }

    toolbar.addEventListener("click", (event) => {
        const button = event.target.closest("button");
        if (!button) return;
        if (button.dataset.menu) {
            open(button);
        } else {
            close();
            if (button.hasAttribute("data-mode")) {
                apply("pageDisplay", button.dataset.mode, !event.detail);
            } else if (button.id === "reader-contents") {
                getElem("slider").click();
            }
        }
    });
    options.addEventListener("click", (event) => {
        const item = event.target.closest("button");
        if (!item || !opener) return;
        const key = opener.dataset.menu;
        close(!event.detail);
        apply(key, item.dataset.value, !event.detail);
    });
    backdrop.addEventListener("click", () => {
        close();
        canvas.focus({preventScroll: true});
    });
    document.addEventListener("pointerdown", (event) => {
        if (opener && !nav.contains(event.target)) close();
    }, true);
    document.addEventListener("focusin", (event) => {
        if (opener && event.target !== backdrop && !menu.contains(event.target) && !toolbar.contains(event.target)) {
            close();
        }
    });
    window.addEventListener("resize", () => close());
    window.addEventListener("blur", () => close());

    function move(event, items, previous, next) {
        if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
        const index = items.indexOf(event.target);
        if (index < 0) return;
        let target;
        if (event.key === previous) target = index - 1;
        else if (event.key === next) target = index + 1;
        else if (event.key === "Home") target = 0;
        else if (event.key === "End") target = items.length - 1;
        else return;
        event.preventDefault();
        items[(target + items.length) % items.length].focus();
    }

    menu.addEventListener("keydown", (event) => {
        if (event.key === "Tab") {
            close(true);
            return;
        }
        move(event, Array.from(options.children), "ArrowUp", "ArrowDown");
    });
    // The desktop-only contents shortcut may disappear when a tablet is
    // attached. Keep the default tab stop on a mode available in both layouts.
    if (!("focusGroup" in HTMLElement.prototype)) {
        const buttons = Array.from(toolbar.querySelectorAll("button"));
        function tabStop(selected) {
            buttons.forEach((button) => {
                button.tabIndex = button === selected ? 0 : -1;
            });
        }
        tabStop(modes[0]);
        // A Tab press can precede the media-query change notification. The
        // contents and alignment buttons can also disappear independently.
        document.addEventListener("keydown", (event) => {
            if (event.key === "Tab" && buttons.some((button) => button.tabIndex === 0 && !button.offsetWidth)) {
                tabStop(toolbar.querySelector("[data-mode][aria-pressed=true]") || modes[0]);
            }
        }, true);
        toolbar.addEventListener("focusin", (event) => tabStop(event.target));
        toolbar.addEventListener("keydown", (event) => {
            move(event, buttons.filter((item) => item.offsetWidth), "ArrowLeft", "ArrowRight");
        });
    }

    function handleKey(event) {
        if (!opener) return false;
        if (event.isComposing || event.ctrlKey || event.altKey || event.metaKey) return true;
        if (event.key === "Escape") {
            event.preventDefault();
            close(true);
        } else if (opener.dataset.menu === "fitMode") {
            const key = Array.from(options.querySelectorAll("kbd")).find(
                (hint) => hint.textContent === event.key.toUpperCase()
            );
            if (key) {
                event.preventDefault();
                key.parentElement.click();
            }
        }
        return true;
    }

    return {sync, handleKey, active: () => !!opener || window.readerControls.active()};
}
