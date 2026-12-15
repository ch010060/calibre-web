/* Keep a single set of disclosures when the theme moves the nav into its drawer. */
(function () {
    "use strict";
    const sidebar = document.querySelector("#scnd-nav.library-sidebar");
    if (!sidebar) return;
    const account = sidebar.closest("nav").dataset.account;
    const key = "caliBlur.groups." + account + ".";
    const personal = sidebar.querySelector("[data-group=personal]");
    const browse = sidebar.querySelector("[data-group=browse]");
    const compact = window.matchMedia("(pointer: coarse), (max-width: 767px)");
    const preferences = {};

    function autoOpen(group, show) {
        if (group && !(group.dataset.group in preferences)) {
            group.open = show || !!group.querySelector("[aria-current]");
        }
    }

    for (const group of sidebar.querySelectorAll("details")) {
        const name = group.dataset.group;
        try {
            const saved = localStorage.getItem(key + name);
            if (saved !== null) {
                preferences[name] = saved === "open";
                group.open = preferences[name];
            }
        } catch (error) {
            // Native disclosures still work when storage is unavailable.
        }
        autoOpen(group, group.open);
        // Only remember explicit user choices, never the initial or live item counts.
        group.querySelector("summary").addEventListener("click", (event) => {
            event.preventDefault();
            group.open = !group.open;
            preferences[name] = group.open;
            try {
                localStorage.setItem(key + name, group.open ? "open" : "closed");
            } catch (error) {
                // Continue using the in-memory preference.
            }
        });
    }

    function fitSidebar() {
        autoOpen(browse, !compact.matches);
    }
    compact.addEventListener("change", fitSidebar);
    fitSidebar();

    function updateCounts(state) {
        if (!state) return;
        const counts = {pages: state.page_count || 0};
        for (const kind of ["favorite", "later", "reading"]) counts[kind] = state[kind].length;
        for (const entry of state.custom) counts["custom-" + entry.id] = entry.count;
        for (const badge of sidebar.querySelectorAll("[data-count]")) {
            badge.textContent = counts[badge.dataset.count] || "";
        }
        autoOpen(personal, !!(state.custom.length || counts.favorite || counts.later || counts.reading || counts.pages));
    }
    document.addEventListener("personal-shelves", (event) => updateCounts(event.detail));
    if (window.PersonalShelves) updateCounts(window.PersonalShelves.get());
}());
