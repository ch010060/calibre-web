/* global showLibraryView */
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

    const root = toolbar.closest(".library-results");
    const filter = root.querySelector("#library-filter");
    const buttons = toolbar.querySelectorAll(".library-view button");
    const density = root.querySelector("#library-density");
    const collection = toolbar.dataset.collection;
    const viewKey = "library.view." + collection;
    let grid = root.querySelector("#row-grid");
    let list = root.querySelector("#row-list");
    if (!grid || !list) return;

    function remember(key, value) {
        try {
            localStorage.setItem(key, value);
        } catch {
            // Private browsing can deny storage. Keep this document usable.
        }
    }
    // Ranked searches with URL filters wait for filterPage() in this task.
    if (!toolbar.querySelector(".library-view [aria-pressed]")) showLibraryView();
    let view = list.hidden ? "grid" : "list";
    buttons.forEach((button) => button.addEventListener("click", () => {
        view = button.id === "list-button" ? "list" : "grid";
        remember(viewKey, view);
        showLibraryView(view);
        if (filter.hasAttribute("data-local")) filterPage();
    }));
    density.addEventListener("change", () => {
        remember("library.density." + view, density.value);
        (view === "list" ? list : grid).dataset.density = density.value;
    });
    // Updating the ancestor during resize delivery can invalidate an earlier
    // grid measurement in WebKit. Coalesce writes at the next frame boundary.
    let toolbarFrame = null;
    new ResizeObserver(() => {
        if (toolbarFrame !== null) return;
        toolbarFrame = requestAnimationFrame(() => {
            toolbarFrame = null;
            const height = getComputedStyle(toolbar).position === "sticky" ? toolbar.offsetHeight : 0;
            const value = height + "px";
            if (root.style.getPropertyValue("--library-tools-height") !== value) {
                root.style.setProperty("--library-tools-height", value);
            }
        });
    }).observe(toolbar);

    // Relevance-ranked searches only have the current page available locally.
    const fields = filter.elements;
    const feedback = root.querySelector("#library-feedback");
    // The bulk action uses the server's complete search, not filtered rows.
    function updateShelf(busy = false) {
        const shelf = document.getElementById("shelf-actions");
        if (shelf) shelf.hidden = busy || Boolean(fields.quick.value || fields.stars.value || fields.read_state.value);
    }
    function filterPage() {
        const fold = (text) => text.normalize("NFKC").toLowerCase();
        const terms = fold(fields.quick.value).trim().split(/\s+/);
        const rows = list.querySelectorAll("tbody tr[data-book-id]");
        let count = 0;
        grid.querySelectorAll(".book[data-book-id]").forEach((book, i) => {
            const values = Array.from(book.querySelectorAll(".library-title-link, .library-credits dd"),
                (item) => item.textContent);
            const text = fold(values.join(" ") + " " + (book.dataset.tags || ""));
            const match = terms.every((term) => text.includes(term)) &&
                (!fields.stars.value || fields.stars.value === book.dataset.rating) &&
                (!fields.read_state.value || fields.read_state.value === book.dataset.readState);
            book.hidden = !match;
            if (rows[i]) rows[i].hidden = !match;
            if (match) count++;
        });
        feedback.firstElementChild.hidden = count > 0;
        updateShelf();
    }
    if (filter.hasAttribute("data-local")) filterPage();

    // Refresh just the result rows and navigation so typing never loses focus.
    const end = document.getElementById("library-end");
    let pending;
    let timer;
    async function refresh(keepPage = false) {
        const url = new URL(keepPage ? window.location.href : filter.action);
        for (const [key, value] of new FormData(filter)) {
            if (value) url.searchParams.set(key, value);
            else if (keepPage) url.searchParams.delete(key);
        }
        const request = new AbortController();
        pending = request;
        root.setAttribute("aria-busy", "true");
        try {
            const response = await fetch(url, {signal: request.signal});
            if (!response.ok) throw new Error("Library query failed");
            const result = document.createElement("template");
            result.innerHTML = await response.text();
            if (pending !== request || request.signal.aborted) return;
            const next = result.content;
            const nextGrid = next.querySelector("#row-grid");
            const nextList = next.querySelector("#row-list");
            if (!nextGrid || !nextList || next.querySelector("#library-filter[data-local]")) {
                window.location.assign(url.href);
                return;
            }
            grid.replaceWith(nextGrid);
            list.replaceWith(nextList);
            grid = nextGrid;
            list = nextList;
            window.PersonalShelves?.mount(root);
            showLibraryView(view);
            feedback.firstElementChild.hidden = !nextGrid.querySelector(".book");
            toolbar.querySelector(".library-title").replaceWith(next.querySelector(".library-title"));
            toolbar.querySelectorAll(".library-order a").forEach((link) => {
                const replacement = next.getElementById(link.id);
                if (replacement) link.href = replacement.getAttribute("href");
            });
            toolbar.querySelector(".library-pager")?.remove();
            const pager = next.querySelector(".library-toolbar .library-pager");
            if (pager) toolbar.append(pager);
            end.replaceChildren(...next.querySelector("#library-end").childNodes);
            initPager();
            history.replaceState(history.state, "", response.redirected ? response.url : url);
            const shelf = next.querySelector("#shelf-actions");
            if (shelf) {
                document.getElementById("shelf-actions")?.remove();
                grid.before(shelf);
            }
            updateShelf();
            if (!keepPage) root.closest(".col-sm-10").scrollTop = 0;
        } catch (error) {
            if (!request.signal.aborted) feedback.lastElementChild.hidden = false;
        } finally {
            if (pending === request) root.removeAttribute("aria-busy");
        }
    }
    if (["personal-favorite", "personal-later", "personal-reading"].includes(collection)) {
        const kind = collection.slice("personal-".length);
        let membership = window.PersonalShelves?.get()?.[kind].join(",") ?? null;
        document.addEventListener("personal-shelves", ({detail}) => {
            const next = detail[kind].join(",");
            if (membership !== null && membership !== next) {
                // Membership changes can affect paging as well as the count.
                clearTimeout(timer);
                if (pending) pending.abort();
                refresh(true);
            }
            membership = next;
        });
    }
    function schedule(delay) {
        clearTimeout(timer);
        if (pending) pending.abort();
        feedback.lastElementChild.hidden = true;
        updateShelf(true);
        if (filter.hasAttribute("data-local")) filterPage();
        else timer = setTimeout(refresh, delay);
    }
    fields.quick.addEventListener("input", (e) => {
        if (!e.isComposing) schedule(260);
    });
    fields.quick.addEventListener("compositionend", () => schedule(260));
    filter.querySelectorAll("select").forEach((item) => item.addEventListener("change", () => schedule(0)));
    filter.addEventListener("submit", (e) => {
        e.preventDefault();
        schedule(0);
    });
    filter.addEventListener("reset", (e) => {
        e.preventDefault();
        fields.quick.value = fields.stars.value = fields.read_state.value = "";
        schedule(0);
    });
    initPager();

    // A list stays text-only until the reader asks to preview a particular cover.
    const preview = root.querySelector("#library-preview");
    const statusForm = preview.querySelector("form");
    const uncertain = new Set();
    let updating = false;
    let floating;
    let hoverTimer;
    let holdTimer;
    let heldLink;
    let startX, startY;
    function previewImage(book) {
        const image = book.querySelector(".library-cover img").cloneNode();
        image.loading = "eager";
        if (image.dataset.src) image.src = image.dataset.src;
        return image;
    }
    function cardFor(link) {
        const id = link.closest("[data-book-id]").dataset.bookId;
        return grid.querySelector("[data-book-id=\"" + id + "\"]");
    }
    function openPreview(link) {
        const book = cardFor(link);
        const title = book.querySelector(".library-title-link");
        preview.querySelector("#library-preview-name").textContent = title.textContent;
        preview.querySelector(".library-preview-go").href = title.href;
        const position = preview.querySelector(".library-preview-position");
        position.textContent = book.dataset.position || position.dataset[book.dataset.readState];
        if (statusForm) {
            statusForm.action = book.dataset.toggleUrl;
            const action = statusForm.querySelector("button");
            const finished = book.dataset.readState === "read";
            statusForm.elements.read_status.disabled = finished;
            action.textContent = finished ? action.dataset.undo : action.dataset.finish;
            action.disabled = updating || uncertain.has(statusForm.action);
            preview.querySelector("[role=alert]").hidden = !uncertain.has(statusForm.action);
        }
        preview.querySelector(".library-preview-cover").replaceChildren(previewImage(book));
        preview.querySelector(".library-preview-fields").replaceChildren(
            book.querySelector(".library-credits").cloneNode(true)
        );
        if (window.PersonalShelves) {
            const id = Number(book.dataset.bookId);
            preview.querySelector(".library-preview-fields").append(
                window.PersonalShelves.button(id, "favorite", true),
                window.PersonalShelves.button(id, "later", true),
                window.PersonalShelves.customSelect(id)
            );
        }
        preview.showModal();
    }
    function hideCover() {
        clearTimeout(hoverTimer);
        if (floating) floating.remove();
    }
    root.addEventListener("pointerover", (event) => {
        const link = event.target.closest("#row-list .library-title-link");
        if (!link || event.pointerType !== "mouse") return;
        hideCover();
        hoverTimer = setTimeout(() => {
            if (!link.isConnected || list.hidden) return;
            const rect = link.getBoundingClientRect();
            floating = previewImage(cardFor(link));
            floating.className = "library-cover-float";
            floating.style.left = Math.min(rect.right + 8, window.innerWidth - 190) + "px";
            floating.style.top = Math.max(6, Math.min(rect.top - 64, window.innerHeight - 275)) + "px";
            document.body.append(floating);
        }, 450);
    });
    root.addEventListener("pointerout", hideCover);
    document.addEventListener("scroll", hideCover, true);
    document.addEventListener("keydown", hideCover);
    root.addEventListener("pointerdown", (event) => {
        clearTimeout(holdTimer);
        heldLink = null;
        const link = event.target.closest(".library-cover,.library-title-link");
        if (!link || event.pointerType !== "touch" || !event.isPrimary) return;
        startX = event.clientX;
        startY = event.clientY;
        holdTimer = setTimeout(() => {
            if (!link.isConnected) return;
            heldLink = link;
            openPreview(link);
        }, 500);
    });
    root.addEventListener("pointermove", (event) => {
        if (event.pointerType === "touch" && Math.hypot(event.clientX - startX, event.clientY - startY) > 10) {
            clearTimeout(holdTimer);
        }
    });
    ["pointerup", "pointercancel"].forEach((type) => {
        document.addEventListener(type, () => clearTimeout(holdTimer));
    });
    root.addEventListener("click", (event) => {
        if (heldLink && heldLink.contains(event.target)) event.preventDefault();
        const button = event.target.closest(".library-peek");
        if (button) openPreview(button);
        heldLink = null;
    });
    preview.querySelector(":scope > button").addEventListener("click", () => preview.close());
    statusForm?.addEventListener("submit", async (event) => {
        event.preventDefault();
        const action = statusForm.querySelector("button");
        if (action.disabled) return;
        updating = action.disabled = true;
        const data = new FormData(statusForm);
        const url = statusForm.action;
        try {
            const response = await fetch(url, {method: "POST", body: data});
            if (!response.ok || response.redirected) throw new Error("Read status not saved");
            // Re-evaluate membership, sort order and bookmarks together.
            window.location.reload();
        } catch {
            // A lost response does not mean the toggle failed. Never retry blindly.
            uncertain.add(url);
            updating = false;
            action.disabled = uncertain.has(statusForm.action);
            preview.querySelector("[role=alert]").hidden = !action.disabled;
        }
    });

    function initPager() {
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
    }
}());
