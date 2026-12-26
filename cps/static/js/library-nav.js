/* The template supplies the navigation geometry. Enhance history and drawer behavior. */
(function () {
    "use strict";
    const nav = document.getElementById("library-nav");
    if (!nav) return;

    if (nav.dataset.books) {
        const books = nav.querySelector(".plexBack a");
        books.parentElement.classList.remove("noBack");
        books.href = nav.dataset.books;
        books.title = nav.dataset.booksLabel;
        books.removeAttribute("data-original-title");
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
    }
    for (const image of nav.querySelectorAll("#account-avatar, #mobile-account-avatar")) {
        image.addEventListener("error", () => image.classList.add("hidden"));
        if (image.complete && !image.naturalWidth) image.classList.add("hidden");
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
