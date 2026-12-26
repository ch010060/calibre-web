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
    function autoOpen(group, show) {
        if (group && !group.hasAttribute("data-explicit")) {
            group.open = show || !!group.querySelector("[aria-current]");
        }
    }

    for (const group of sidebar.querySelectorAll("details")) {
        const name = group.dataset.group;
        // Only remember explicit user choices, never the initial or live item counts.
        group.querySelector("summary").addEventListener("click", (event) => {
            event.preventDefault();
            group.open = !group.open;
            group.dataset.explicit = "";
            try {
                localStorage.setItem(key + name, group.open ? "open" : "closed");
            } catch (error) {
                // Continue using the in-memory preference.
            }
        });
    }

    function fitSidebar() {
        autoOpen(browse, !compact.matches);
        if (!compact.matches) autoOpen(personal, true);
    }
    compact.addEventListener("change", fitSidebar);
    fitSidebar();

    let lastPins;
    function renderPins(state) {
        const list = sidebar.querySelector(".ls-custom");
        const signature = JSON.stringify(state.pins);
        if (signature && signature === lastPins) return !list.hidden;
        lastPins = signature;
        if (Array.isArray(state.pins)) {
            const links = document.createDocumentFragment();
            for (const pin of state.pins) {
                const smart = pin.kind === "smart";
                const row = document.createElement("li");
                const link = document.createElement("a");
                const label = document.createElement("span");
                row.id = (smart ? "nav_smart-" : "nav_shelf-") + pin.id;
                row.classList.toggle("ls-smart", smart);
                link.href = pin.url;
                link.title = label.textContent = pin.name;
                if (list.dataset.selected === pin.kind + "-" + pin.id) link.setAttribute("aria-current", "page");
                link.append(personal.querySelector("[data-symbol=" + pin.kind + "]").content.cloneNode(true), label);
                if (!smart) {
                    const count = document.createElement("small");
                    count.dataset.count = "custom-" + pin.id;
                    link.append(count);
                }
                row.append(link);
                links.append(row);
            }
            list.replaceChildren(links);
        } else {
            // Old accounts without preferences omit pins. Another device may
            // also have removed the last smart shelf since this page loaded.
            const active = new Set(state.custom.map((entry) => "nav_shelf-" + entry.id));
            for (const row of list.querySelectorAll("li")) {
                if (!active.has(row.id)) row.remove();
            }
        }
        list.hidden = !list.childElementCount;
        return !list.hidden;
    }

    let receivedCounts = false;
    function updateCounts(state) {
        if (!state) return;
        const pinned = renderPins(state);
        const counts = {pages: state.page_count || 0};
        for (const kind of ["favorite", "later", "reading"]) counts[kind] = state[kind].length;
        for (const badge of document.querySelectorAll("[data-collection-count]")) {
            badge.textContent = counts[badge.dataset.collectionCount] || "";
        }
        for (const entry of state.custom) counts["custom-" + entry.id] = entry.count;
        for (const badge of sidebar.querySelectorAll("[data-count]")) {
            badge.textContent = counts[badge.dataset.count] || "";
        }
        // The drawer may already be in use when the first shelf response arrives.
        // Preserve its current disclosure until the next explicit refresh or interaction.
        if (receivedCounts || !compact.matches || !sidebar.closest("dialog[open], .navbar-collapse.in, .navbar-collapse.collapsing")) {
            autoOpen(personal, !compact.matches || !!(pinned || counts.favorite || counts.later || counts.reading || counts.pages));
        }
        receivedCounts = true;
    }
    document.addEventListener("personal-shelves", (event) => updateCounts(event.detail));
    if (window.PersonalShelves) updateCounts(window.PersonalShelves.get());
}());
