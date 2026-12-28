(function () {
    "use strict";
    const root = document.getElementById("creator-center");
    if (!root) return;
    const one = (selector) => root.querySelector(selector);
    const all = (selector) => Array.from(root.querySelectorAll(selector));
    const url = new URL(location.href);
    const tabs = all("[data-cc-tab]");
    const filters = all("[data-cc-filter]");
    const entries = all(".cc-entry");
    const dates = all(".cc-date");
    const sort = one("#cc-sort");
    const cards = all(".cc-card");
    const markAll = one("#cc-all");
    const error = one("#cc-error");
    const density = one("#cc-density");
    const compactKey = "creator-center-density:" + root.dataset.account;
    let tab = url.searchParams.get("tab") || "feed";
    let filter = url.searchParams.get("filter") || "all";
    if (!tabs.some((b) => b.dataset.ccTab === tab)) tab = "feed";
    if (!filters.some((b) => b.dataset.ccFilter === filter)) filter = "all";
    sort.value = url.searchParams.get("sort") || "latest";
    if (!sort.value) sort.value = "latest";
    let compact = url.searchParams.get("density") === "list";
    try {
        if (!url.searchParams.has("density")) compact = localStorage.getItem(compactKey) === "list";
    } catch {
        // Browser storage can be unavailable in a private tab.
    }

    function remember() {
        const params = url.searchParams;
        params.set("tab", tab);
        params.set("filter", filter);
        params.set("sort", sort.value);
        params.set("density", compact ? "list" : "grid");
        history.replaceState(history.state, "", url);
    }

    function showBooks() {
        filters.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.ccFilter === filter)));
        const hero = one("#cc-hero");
        if (hero) hero.hidden = filter !== "all";
        entries.forEach((entry) => {
            entry.hidden = filter === "unseen" ? entry.dataset.seen === "1" :
                filter !== "all" && !entry.querySelector("[data-cc-kind=" + filter + "]");
        });
        dates.forEach((date) => {
            let entry = date.nextElementSibling;
            while (entry && entry.classList.contains("cc-entry") && entry.hidden) entry = entry.nextElementSibling;
            date.hidden = !entry || !entry.classList.contains("cc-entry");
        });
        one("#cc-no-items").hidden = entries.some((entry) => !entry.hidden);
    }

    function showPeople() {
        const visible = cards.filter((card) => {
            card.hidden = card.dataset.ccSection !== tab;
            return !card.hidden;
        });
        const key = sort.value;
        visible.sort((a, b) => {
            if (key === "name") return a.dataset.name.localeCompare(b.dataset.name);
            if (key === "count" || key === "unread") return Number(b.dataset[key]) - Number(a.dataset[key]);
            return b.dataset[key].localeCompare(a.dataset[key]);
        });
        one("#cc-cards").append(...visible);
        one("#cc-no-creators").hidden = visible.length > 0;
    }

    function show() {
        root.classList.toggle("cc-compact", compact);
        density.setAttribute("aria-pressed", String(compact));
        tabs.forEach((button) => {
            const active = button.dataset.ccTab === tab;
            button.setAttribute("aria-pressed", String(active));
            if (active) one("#cc-kind").textContent = button.firstChild.textContent.trim();
        });
        one("#cc-feed").hidden = tab !== "feed";
        one("#cc-library").hidden = tab === "feed";
        markAll.hidden = tab !== "feed" || one("#cc-count").textContent === "0";
        if (tab === "feed") showBooks();
        else showPeople();
    }

    function sync(data) {
        const byId = new window.Map(data.items.map((item) => [item.uuid, item]));
        // A new batch or an unfollow elsewhere changes the list itself.
        if (byId.size !== entries.length || entries.some((e) => !byId.has(e.dataset.uuid))) {
            location.reload();
            return;
        }
        const counts = new window.Map();
        entries.forEach((entry) => {
            const item = byId.get(entry.dataset.uuid);
            entry.dataset.seen = item.seen ? "1" : "0";
            if (!item.seen) item.reasons.forEach((k) => counts.set(k, (counts.get(k) || 0) + 1));
        });
        all("[data-cc-key]").forEach((el) => {
            const n = counts.get(el.dataset.ccKey) || 0;
            el.textContent = n;
            el.hidden = !n;
        });
        one("#cc-count").textContent = data.unseen;
        show();
    }

    async function mark(button) {
        if (root.getAttribute("aria-busy") === "true") return;
        const ids = button === markAll ? entries.filter((e) => e.dataset.seen === "0").map((e) => e.dataset.uuid) :
            [button.closest(".cc-entry").dataset.uuid];
        error.hidden = true;
        root.setAttribute("aria-busy", "true");
        try {
            for (let i = 0; i < ids.length; i += 500) {
                sync(await window.CreatorFollow.seen(ids.slice(i, i + 500)));
            }
            if (button === document.activeElement && !button.offsetWidth) {
                tabs[0].focus({preventScroll: true});
            }
        } catch {
            error.textContent = root.dataset.error;
            error.hidden = false;
        } finally {
            root.removeAttribute("aria-busy");
        }
    }

    root.addEventListener("click", (event) => {
        const button = event.target.closest("button");
        if (!button) return;
        const data = button.dataset;
        if (button === markAll || button.classList.contains("cc-check")) return mark(button);
        if (data.ccSlide) {
            all(".cc-slide").forEach((slide, i) => {
                slide.hidden = i !== Number(data.ccSlide);
            });
            all("[data-cc-slide]").forEach((dot) => dot.setAttribute("aria-pressed", String(dot === button)));
            return;
        }
        if (button === density) {
            compact = !compact;
            try {
                localStorage.setItem(compactKey, compact ? "list" : "grid");
            } catch {
                // The URL still preserves this choice.
            }
        } else if (data.ccTab || data.ccOpen) {
            tab = data.ccTab || data.ccOpen;
        } else if (data.ccFilter) {
            filter = data.ccFilter;
        } else {
            return;
        }
        show();
        remember();
        if (data.ccOpen) one("[data-cc-tab=" + tab + "]").focus();
    });
    sort.addEventListener("change", () => {
        showPeople();
        remember();
    });
    show();
}());
