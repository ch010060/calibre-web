/* Enhance the existing caliBlur controls after it builds the account menu.
   Keep the actual links, permission checks, Bootstrap handlers and search form. */
(function () {
    "use strict";
    const nav = document.getElementById("library-nav");
    if (!nav) return;

    function decorate(selector, path, label) {
        const control = nav.querySelector(selector);
        if (!control) return;
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        const shape = document.createElementNS(svg.namespaceURI, "path");
        shape.setAttribute("d", path);
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("aria-hidden", "true");
        svg.appendChild(shape);
        if (label) {
            const text = document.createElement("span");
            text.className = "nav-caption";
            text.textContent = label;
            control.appendChild(text);
        }
        const caption = control.querySelector(".hidden-sm") || control;
        control.setAttribute("aria-label", caption.textContent.trim() || nav.querySelector("#top_user").dataset.text);
        control.prepend(svg);
    }

    decorate(".home-btn a", "M2 11 12 3l10 8M5 9v11h5v-6h4v6h5V9", document.body.dataset.text);
    if (nav.dataset.books) {
        const books = nav.querySelector(".plexBack a");
        books.parentElement.classList.remove("noBack");
        books.href = nav.dataset.books;
        books.title = nav.dataset.booksLabel;
        books.removeAttribute("data-original-title");
        decorate(".plexBack a", "M4 4v16M8 4v16M12 4v16M16 4l5 16", nav.dataset.booksLabel);
    } else {
        const back = nav.querySelector(".plexBack a");
        const home = nav.querySelector(".home-btn a");
        // A cold restore can have NF state but a different document.referrer.
        const previous = history.state?.libraryPage?.previous || document.referrer;
        const source = previous && new URL(previous);
        back.href = source && source.origin === location.origin && source.href !== location.href &&
            !/\/(?:login|logout|read\/.*)\/?$/.test(source.pathname) ? source.href : home.href;
        // Prefer the original document (with its filters and scroll position)
        // only when we can verify the immediately preceding history entry.
        back.addEventListener("click", (event) => {
            const stack = window.navigation;
            if (window !== window.top || !stack?.canGoBack || event.defaultPrevented ||
                event.button || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
            const prior = stack.entries()[stack.currentEntry.index - 1];
            if (prior?.url === back.href) {
                event.preventDefault();
                history.back();
            }
        });
        decorate(".plexBack a", "M20 12H4m7-7-7 7 7 7", document.body.dataset.textback);
    }
    decorate("#query_submit", "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0M16 16l5 5");
    decorate("#advanced_search", "M3 7h5m5 0h8M3 17h9m5 0h4M8 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0M12 17a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0");
    decorate("#top_tasks", "M3 6l2 2 4-5m3 3h9M3 14l2 2 4-5m3 3h9M12 20h9");
    decorate("#top_admin", "M9 4l.8-2h4.4l.8 2 2.3 1.3 2-.3 2.2 3.9-1.5 1.6v3l1.5 1.6-2.2 3.9-2-.3L15 20l-.8 2H9.8L9 20l-2.3-1.3-2 .3-2.2-3.9L4 13.5v-3L2.5 8.9 4.7 5l2 .3L9 4ZM15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0");
    decorate(".profileDrop", "M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21a8 7 0 1 1 16 0");
    const avatar = nav.querySelector("#account-avatar");
    if (avatar) {
        nav.querySelector(".profileDrop").prepend(avatar);
        // The narrow header opens the drawer with a separate button.
        const toggle = nav.querySelector(".navbar-toggle");
        if (toggle) {
            const mobile = avatar.cloneNode(false);
            mobile.id = "mobile-account-avatar";
            toggle.appendChild(mobile);
        }
        for (const image of nav.querySelectorAll("#account-avatar, #mobile-account-avatar")) {
            image.addEventListener("error", () => image.classList.add("hidden"));
            if (image.complete && !image.naturalWidth) image.classList.add("hidden");
        }
    }
    // The theme scrolls an inner pane. A history traversal without bfcache
    // may restore only the viewport, leaving the actual list at its top.
    const pane = document.querySelector("#personal-home, .library-results, .comic-gallery")?.closest(".col-sm-10");
    const account = document.querySelector("nav.navigation")?.dataset.account;
    if (pane && account && window === window.top) {
        const saved = history.state?.libraryScroll;
        // Relevance filters are local only. Restore them before library.js
        // first evaluates the rows, without sending a new search.
        const local = pane.querySelectorAll("#library-filter[data-local] :is(input[type=search], select)");
        if (saved?.account === account && performance.getEntriesByType("navigation")[0]?.type === "back_forward") {
            for (const field of local) field.value = saved.filters?.[field.name] ?? field.value;
            window.addEventListener("pageshow", () => {
                pane.scrollTop = saved.top;
            }, {once: true});
        }
        // WebKit can discard replaceState during pagehide. Save on a native
        // link activation, after NF and immersive handlers have opted out.
        window.addEventListener("click", (event) => {
            if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey ||
                event.shiftKey || event.altKey || !event.target.closest("a[href]:not([target], [download])")) return;
            const filters = Object.fromEntries(Array.from(local, (field) => [field.name, field.value]));
            history.replaceState({...history.state, libraryScroll: {account, top: pane.scrollTop, filters}}, "");
        });
    }

    const main = nav.querySelector("#main-nav");
    const profile = main.querySelector(".profileDropli");
    const links = main.querySelectorAll(":scope > .top_tasks, :scope > .top_admin");
    const search = nav.querySelector("#advanced_search").closest("ul");
    const actions = Array.from(search.children).reverse();
    const desktop = window.matchMedia("(min-width: 768px)");
    const compact = window.matchMedia("(min-width: 768px) and (max-width: 1050px)");
    function fitNavbar() {
        if (compact.matches) {
            profile.prepend(...links);
        } else {
            main.append(...links);
        }
        // caliBlur hides the separate search group in its mobile drawer.
        if (desktop.matches) {
            search.append(...actions);
            main.append(profile.parentElement);
        } else {
            main.prepend(profile.parentElement);
            main.append(...actions);
        }
    }
    desktop.addEventListener("change", fitNavbar);
    compact.addEventListener("change", fitNavbar);
    fitNavbar();
}());
