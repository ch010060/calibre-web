/* eslint-env es6 */
(function initPageFavoriteGallery() {
    "use strict";

    const root = document.getElementById("favorite-gallery");
    const {payload, words} = JSON.parse(document.getElementById("fg-state").textContent);
    const {items} = payload;
    const results = root.querySelector("#fg-results");
    const pager = root.querySelector(".fg-pager");
    const preview = root.querySelector("#fg-preview");
    const search = root.querySelector("#fg-search");
    const controls = {
        book: root.querySelector("#fg-book"),
        orientation: root.querySelector("#fg-orientation"),
        order: root.querySelector("#fg-order")
    };
    const notice = root.querySelector("#fg-notice");
    const undoButton = notice.querySelector("button");
    const panel = root.closest(".col-sm-10");
    const pageSize = 48;
    const collator = new Intl.Collator([], {numeric: true, sensitivity: "base"});
    const fold = (text) => text.normalize("NFKC").toLowerCase();
    const byBook = (a, b) => collator.compare(a.title, b.title) || a.book - b.book || a.page - b.page;
    const params = new URLSearchParams(location.search);
    let grouped = params.get("by") === "book";
    let page = Math.max(1, Math.floor(Number(params.get("page")) || 1));
    let playable = [];
    let busy = false;
    let timer;
    let undo;

    function updateBooks() {
        const books = new Map();
        for (const item of items) books.set(item.book, item.title);
        const options = Array.from(books, ([id, title]) => new Option(title, id));
        const select = controls.book;
        const current = select.value;
        select.replaceChildren(select.firstElementChild, ...options.sort((a, b) => collator.compare(a.text, b.text)));
        select.value = current;
        if (select.selectedIndex < 0) select.selectedIndex = 0;
    }

    function remember() {
        if (document.getElementById("comic-immersive")?.open) return;
        // Keep free text out of request logs. Scope restoration to this history entry.
        const url = new URL(location.href);
        url.searchParams.set("by", grouped ? "book" : "time");
        url.searchParams.set("page", page);
        for (const [key, field] of Object.entries(controls)) {
            if (field.value) url.searchParams.set(key, field.value);
            else url.searchParams.delete(key);
        }
        const gallery = {owner: root.dataset.owner, search: search.value, y: panel.scrollTop, windowY: window.scrollY};
        try {
            history.replaceState({...history.state, gallery}, "", url);
        } catch {
            // A browser may throttle history writes during rapid input or navigation.
        }
    }

    function selectItems() {
        const keywords = fold(search.value.trim()).split(/\s+/);
        const orientation = controls.orientation.value;
        const book = controls.book.value;
        const rows = items.filter((item) => {
            if (book && String(item.book) !== book) return false;
            if (orientation && item.wide !== (orientation === "landscape")) return false;
            if (!keywords[0]) return true;
            const fields = fold([item.title, item.author, item.page].join(" "));
            return keywords.every((word) => fields.includes(word));
        });
        if (controls.order.value === "oldest") rows.reverse();
        if (controls.order.value === "title") rows.sort(byBook);
        const books = new Map();
        for (const row of rows) {
            if (!books.has(row.book)) books.set(row.book, []);
            books.get(row.book).push(row);
        }
        if (grouped) {
            // Order groups by the first match, but always show each book in page order.
            return {rows: Array.from(books.values()).flatMap((group) => group.sort(byBook)), books};
        }
        return {rows, books};
    }

    function makeCard(item, first) {
        const card = root.querySelector("#fg-card").content.firstElementChild.cloneNode(true);
        card.classList.toggle("fg-wide", item.wide);
        const picture = card.querySelector(".fg-picture");
        const img = picture.querySelector("img");
        const number = words.page.replace("{n}", item.page);
        const label = item.title + " · " + number;
        picture.querySelector(".fg-page").textContent = number;
        if (item.unresolved) {
            img.replaceWith(words.missing);
            picture.classList.add("fg-missing");
            picture.href = item.gallery;
        } else {
            picture.href = item.reader;
            picture.setAttribute("aria-label", label);
            picture.addEventListener("click", (event) => {
                if (!window.FavoritePreview || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                window.FavoritePreview.open(playable, item);
            });
            img.loading = first ? "eager" : "lazy";
            img.decoding = "async";
            img.onerror = () => img.replaceWith(words.noThumb);
            img.src = item.thumb;
        }
        const star = card.querySelector(".fg-remove");
        star.title = words.remove + " · " + label;
        star.setAttribute("aria-label", star.title);
        star.addEventListener("click", () => remove(item));
        const link = card.querySelector(".fg-caption");
        link.href = item.gallery;
        link.querySelector("strong").textContent = item.title;
        link.querySelector("small").textContent = item.author;
        return card;
    }

    function updateResume(link) {
        const entry = payload.resume?.[link.dataset.resumeKey];
        link.hidden = !entry || entry.page === Number(link.dataset.currentPage);
        if (link.hidden) {
            link.removeAttribute("href");
            link.textContent = "";
        } else {
            link.href = entry.url;
            link.textContent = words.resume.replace("{n}", entry.page);
        }
    }

    function makeGroup(item, entries) {
        const group = root.querySelector("#fg-work").content.firstElementChild.cloneNode(true);
        group.querySelector("h2").textContent = item.title;
        group.querySelector("img").src = item.cover;
        const count = words.pages.replace("{n}", entries.length);
        group.querySelector("small").textContent = [item.author, count].filter(Boolean).join(" · ");
        group.querySelector(".fg-book-link").href = item.gallery;
        const resolved = entries.find((row) => !row.unresolved);
        if (resolved) {
            const link = group.querySelector(".fg-resume");
            link.dataset.resumeKey = resolved.book + ":" + resolved.format;
            updateResume(link);
        }
        return group;
    }

    function render() {
        const {rows, books} = selectItems();
        const pages = Math.max(1, Math.ceil(rows.length / pageSize));
        page = Math.min(page, pages);
        playable = rows.filter((item) => !item.unresolved);
        preview.hidden = !window.FavoritePreview;
        preview.disabled = !playable.length;
        root.querySelectorAll("[data-view]").forEach((button) => {
            button.setAttribute("aria-pressed", String(grouped === (button.dataset.view === "book")));
        });
        root.querySelector("#fg-count").textContent = words.count.replace("{pages}", rows.length).replace("{books}", books.size);
        const tabCount = root.querySelector("[data-collection-count=pages]");
        if (tabCount) tabCount.textContent = items.length || "";
        root.querySelector(".fg-empty").hidden = !!rows.length;
        root.querySelector("#fg-first-use").hidden = !!items.length;
        root.querySelector("#fg-no-match").hidden = !items.length;
        root.querySelector(".fg-filters").hidden = !items.length;
        const visible = rows.slice((page - 1) * pageSize, page * pageSize);
        results.classList.toggle("fg-grid", !grouped);
        results.replaceChildren();
        let grid = results;
        visible.forEach((item, index) => {
            if (grouped && (!index || item.book !== visible[index - 1].book)) {
                const group = makeGroup(item, books.get(item.book));
                results.append(group);
                grid = group.querySelector(".fg-grid");
            }
            grid.append(makeCard(item, !index));
            if (grouped && (index === visible.length - 1 || visible[index + 1].book !== item.book)) {
                const slots = grid.childElementCount + grid.querySelectorAll(".fg-wide").length;
                grid.classList.toggle("fg-fit-five", slots === 5);
            }
        });
        pager.hidden = pages === 1;
        pager.querySelector("span").textContent = page + " / " + pages;
        pager.querySelector("#fg-prev").disabled = page === 1;
        pager.querySelector("#fg-next").disabled = page === pages;
    }

    function selectPage(number) {
        page = number;
        render();
        panel.scrollTop = 0;
        window.scrollTo(0, 0);
        remember();
    }

    function notify(message, token) {
        clearTimeout(timer);
        undo = token;
        notice.querySelector("span").textContent = message;
        undoButton.hidden = !token;
        notice.hidden = false;
        timer = setTimeout(() => {
            notice.hidden = true;
        }, 6000);
    }

    async function post(url, data) {
        const response = await fetch(url, {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-CSRFToken": root.dataset.csrf},
            body: JSON.stringify(data)
        });
        if (!response.ok || response.redirected) throw new Error("Page favorite update rejected");
        return response.json();
    }

    async function remove(item) {
        if (busy || !items.includes(item)) return;
        busy = true;
        try {
            const {undo: token} = await post(payload.remove, {id: item.id});
            items.splice(items.indexOf(item), 1);
            updateBooks();
            render();
            remember();
            window.PersonalShelves?.refresh();
            notify(words.removed, token);
        } catch {
            notify(words.error);
        } finally {
            busy = false;
        }
    }

    undoButton.addEventListener("click", async () => {
        if (busy || !undo) return;
        busy = true;
        try {
            await post(payload.undo, {undo});
            // Restored records can have a new key and new preview and reader URLs.
            remember();
            location.reload();
        } catch {
            busy = false;
            notify(words.error);
        }
    });

    updateBooks();
    const saved = history.state?.gallery?.owner === root.dataset.owner ? history.state.gallery : null;
    search.value = saved?.search || "";
    for (const [key, field] of Object.entries(controls)) {
        field.value = params.get(key) || "";
        if (field.selectedIndex < 0) field.selectedIndex = 0;
        field.addEventListener("change", () => selectPage(1));
    }
    root.querySelectorAll("[data-view]").forEach((button) => button.addEventListener("click", () => {
        grouped = button.dataset.view === "book";
        selectPage(1);
    }));
    search.addEventListener("input", () => selectPage(1));
    root.querySelector("#fg-no-match button").addEventListener("click", () => {
        search.value = controls.book.value = controls.orientation.value = "";
        selectPage(1);
        search.focus();
    });
    pager.querySelector("#fg-prev").addEventListener("click", () => selectPage(page - 1));
    pager.querySelector("#fg-next").addEventListener("click", () => selectPage(page + 1));
    preview.addEventListener("click", () => window.FavoritePreview.open(playable, playable[0]));
    window.PageFavoriteGallery = {remove, updateResume};
    window.addEventListener("pagehide", remember);
    let validation;
    window.addEventListener("pagehide", () => validation?.abort());
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) validate();
    });
    window.addEventListener("calibre-comic-return", validate);
    async function validate() {
        validation?.abort();
        validation = new AbortController();
        const {signal} = validation;
        try {
            const response = await fetch(location.href, {cache: "no-store", signal});
            if (!response.ok || response.redirected) throw new Error();
            const fragment = document.createElement("template");
            fragment.innerHTML = await response.text();
            if (signal.aborted) return;
            const fresh = fragment.content.querySelector("#favorite-gallery");
            if (!fresh || !fresh.dataset.owner || fresh.dataset.owner !== root.dataset.owner) throw new Error();
            const next = JSON.parse(fragment.content.querySelector("#fg-state").textContent);
            root.dataset.csrf = fresh.dataset.csrf;
            window.PersonalShelves?.refreshTokens?.(fragment.content);
            // A reader return can change the bookmark alone. Preserve thumbnails and scroll.
            if (JSON.stringify(next.payload.resume) !== JSON.stringify(payload.resume)) {
                payload.resume = next.payload.resume;
                document.querySelectorAll("#favorite-gallery [data-resume-key], #fp-resume").forEach(updateResume);
            }
            if (JSON.stringify(next.payload) !== JSON.stringify(payload) ||
                JSON.stringify(next.words) !== JSON.stringify(words)) {
                remember();
                location.reload();
            }
        } catch {
            if (!signal.aborted) location.reload();
        }
    }
    render();
    if (saved) {
        panel.scrollTop = saved.y;
        window.scrollTo(0, saved.windowY);
    }
}());
