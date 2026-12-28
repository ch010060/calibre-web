/* eslint-env es2021 */
(function () {
    "use strict";
    const hub = document.getElementById("gallery-hub");
    const grid = document.getElementById("thumbs-grid");
    const pages = grid?.galleryPages;
    const meta = hub?.closest(".comic-gallery .book-meta");
    const toolbar = meta?.querySelector("#gallery-toolbar");
    if (!toolbar || !pages?.favorites || !window.HTMLDialogElement) return;

    const bar = meta.querySelector("#favorite-pages");
    const t = (zh, en) => bar.dataset.zh === "1" ? zh : en;
    const one = (selector) => hub.querySelector(selector);
    const labels = {
        new: t("未讀", "Unread"), reading: t("閱讀中", "Reading"), done: t("已讀", "Finished"),
        again: t("待重讀", "Read again"), rereading: t("重讀中", "Rereading")
    };
    function el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text) node.textContent = text;
        if (tag === "button") node.type = "button";
        return node;
    }
    async function get(url, signal) {
        const response = await fetch(url, {cache: "no-store", priority: "low", signal});
        if (response.redirected || [401, 403, 404].includes(response.status)) {
            if (url === hub.dataset.status) location.reload();
            throw new Error("Gallery unavailable", {cause: "denied"});
        }
        if (!response.ok) throw new Error("Gallery unavailable");
        return response.json();
    }

    const byline = one(".gh-byline");
    const primary = one(".gh-primary");
    const icon = primary.querySelector("svg");
    const restart = one(".gh-restart");
    const sheet = one(".gh-sheet");
    one(".gh-menu").onclick = (event) => {
        event.currentTarget.focus({preventScroll: true});
        sheet.showModal();
    };
    sheet.querySelector("button").onclick = () => sheet.close();
    sheet.addEventListener("click", (event) => {
        if (event.target.closest("a[href]")) sheet.close();
        if (event.target !== sheet) return;
        const rect = sheet.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
            event.clientY < rect.top || event.clientY > rect.bottom) sheet.close();
    });
    const locate = bar.querySelector(".gh-locate");
    locate.onclick = () => grid.dispatchEvent(new Event("gallery-locate"));
    for (const id of ["thumbs-prev", "thumbs-next"]) {
        const button = document.getElementById(id);
        button.title = button.textContent;
        button.setAttribute("aria-label", button.title);
        button.textContent = id === "thumbs-prev" ? "‹" : "›";
    }

    function update(state) {
        const {status, total, when} = state;
        const resume = status === "reading" || status === "rereading";
        const again = status === "done" || status === "again";
        const page = status === "done" ? total : resume ? state.page : 0;
        const value = total ? Math.min(100, Math.round(100 * page / total)) : 0;
        const label = resume ? t("繼續第 " + page + " 頁", "Resume p. " + page) :
            again ? t("重新閱讀", "Read again") : t("開始閱讀", "Start reading");
        primary.textContent = primary.title = label;
        if (icon) primary.prepend(icon);
        primary.setAttribute("aria-label", label);
        primary.href = grid.dataset.readUrlBase + (again ? "?source=collection" : "");
        restart.hidden = !resume;
        grid.dataset.position = page ? String(page) : "";
        grid.dispatchEvent(new Event("gallery-position"));
        locate.hidden = !page;
        locate.textContent = t("定位第 " + page + " 頁", "Locate p. " + page);
        one(".gh-status strong").textContent = total ? page + " / " + total + t(" 頁", " pp.") :
            labels[status] + (page ? " · " + page : "");
        one(".gh-status").title = labels[status];
        const time = one("time");
        time.textContent = when ? new Date(when).toLocaleDateString() : "";
        time.title = when ? new Date(when).toLocaleString() : "";
        one(".gh-status b").textContent = total ? value + "%" : "";
        one("progress").value = value;
        one("progress").hidden = !total;
    }
    update(JSON.parse(hub.dataset.state));
    window.initGalleryTags?.();
    window.initGalleryScroll?.(grid, meta, bar, t);
    locate.disabled = false;

    const dialog = one(".gh-dialog");
    const body = one(".gh-body");
    const heading = one("#gh-heading");
    function show(label, ...content) {
        heading.textContent = label;
        body.replaceChildren(...content);
        if (!dialog.open) dialog.showModal();
    }
    dialog.addEventListener("close", () => {
        dialog.onkeydown = null;
        body.replaceChildren();
    });
    dialog.addEventListener("click", (event) => {
        if (event.target === dialog || event.target.closest("a")) dialog.close();
    });

    const saved = pages.favorites;
    function preview(number) {
        const image = el("img", "gh-preview");
        const left = el("button", "", "‹");
        const right = el("button", "", "›");
        const read = el("a", "gh-primary");
        const star = el("button");
        const controls = el("div", "gh-controls");
        left.setAttribute("aria-label", t("上一頁", "Previous page"));
        right.setAttribute("aria-label", t("下一頁", "Next page"));
        read.dataset.comicReader = "";
        controls.append(left, read, star, right);
        // Keep browsing order stable even when removing a favorite in the dialog.
        const order = saved.filtered ? saved.pages.map((item) => item.page) : null;
        let saving = false;
        function move(delta) {
            const next = order ? order[order.indexOf(number) + delta] : number + delta;
            if (!next || next > pages.count()) return;
            number = next;
            left.disabled = number === (order ? order[0] : 1);
            right.disabled = number === (order ? order[order.length - 1] : pages.count());
            const item = saved.pages.find((row) => row.page === number);
            const label = t("第 " + number + " 頁", "Page " + number);
            heading.textContent = image.alt = label + " / " + pages.count();
            if (image.getAttribute("src") !== pages.preview(number)) image.src = pages.preview(number);
            read.textContent = t("從這頁閱讀", "Read here");
            read.href = grid.dataset.readUrlBase + (item ? "?favorite=" + item.id : "?p=" + number);
            star.textContent = item ? "★" : "☆";
            star.setAttribute("aria-label", item ? t("取消收藏此頁", "Unsave page") : t("收藏此頁", "Save page"));
            star.setAttribute("aria-pressed", String(!!item));
            star.disabled = saving || bar.querySelectorAll("[role=group] button")[1].disabled;
            star.onclick = async () => {
                saving = star.disabled = true;
                await saved.load({page: number, name: item?.name || null}, !item);
                saving = false;
                if (image.isConnected) move(0);
            };
        }
        left.onclick = () => move(-1);
        right.onclick = () => move(1);
        dialog.onkeydown = (event) => {
            if (event.key === "ArrowLeft") left.click();
            if (event.key === "ArrowRight") right.click();
        };
        show("", image, controls);
        const sync = () => move(0);
        grid.addEventListener("gallery-saved-pages", sync);
        dialog.addEventListener("close", () => grid.removeEventListener("gallery-saved-pages", sync), {once: true});
        move(0);
    }
    grid.addEventListener("click", (event) => {
        const link = event.target.closest("a[data-page]");
        if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        preview(Number(link.dataset.page));
    });

    const discover = meta.querySelector(".gh-discover");
    const languages = new Map([["jpn", t("日文", "Japanese")], ["zho", t("中文", "Chinese")],
        ["eng", t("英文", "English")], ["kor", t("韓文", "Korean")]]);
    function cards(group, limit) {
        const row = el("div", "gh-cards");
        row.dataset.galleryList = "";
        row.dataset.readingOrder = group.books.map((book) => book.id).join(",");
        row.dataset.sourceLabel = group.name;
        if (group.more || group.count > group.books.length) row.dataset.partial = "";
        group.books.slice(0, limit).forEach((book) => {
            const link = el("a");
            link.href = book.url;
            link.dataset.hubBook = "";
            link.title = book.title;
            const img = el("img");
            img.loading = "lazy";
            img.fetchPriority = "low";
            img.alt = "";
            img.dataset.jacket = book.cover;
            const info = el("span", "", book.title);
            const state = book.later ? t("想讀", "Want to read") : labels[book.status];
            link.append(img, info, el("small", "", book.author || book.reason || state));
            if (book.kind || book.lang) {
                const details = [languages.get(book.lang) || book.lang, book.kind, book.pages && book.pages + t(" 頁", " pp."),
                    state].filter(Boolean).join(" · ");
                link.append(el("small", "gh-book-info", details));
                link.title = [book.title, book.author, details].filter(Boolean).join("\n");
            }
            if (book.author && book.reason) link.append(el("small", "gh-reason", book.reason));
            row.append(link);
        });
        // Register after the caller attaches the row, releasing any replaced cards.
        queueMicrotask(window.resetJackets);
        return row;
    }
    function authorLink(group) {
        if (!(group.count > group.books.length)) return;
        return Array.from(byline.querySelectorAll(".gh-author a"))
            .find((a) => (new URL(a.href).searchParams.get("who") ||
                a.pathname.split("/").filter(Boolean).pop()) === String(group.id));
    }
    function suggest({authors, similar}) {
        const groups = authors.slice();
        const label = authors.length ? t("同作者作品", "By the same author") : t("相似作品", "Similar");
        if (similar.length) groups.push({name: t("相似作品", "Similar"), books: similar, count: similar.length});
        discover.replaceChildren();
        if (!groups.length) return;
        const more = el("button", "gh-more", label + " " + groups[0].count + " ›");
        more.onclick = () => {
            dialog.onkeydown = null;
            const sections = groups.map((group) => {
                const section = el("section");
                const h = el("h3", "", group.name + " · " + group.count);
                const link = authorLink(group);
                if (link) {
                    const all = el("a", "", t("查看全部", "View all"));
                    all.href = link.href;
                    h.append("　", all);
                }
                section.append(h, cards(group, group.books.length));
                return section;
            });
            show(t("更多作品", "More books"), ...sections);
        };
        discover.append(more, cards(groups[0], 3));
    }
    function discoveryPage(offset, signal) {
        const url = new URL(hub.dataset.discovery, location.href);
        url.searchParams.set("offset", offset);
        url.searchParams.set("limit", offset ? 24 : 6);
        return get(url, signal);
    }
    function showDiscovery({authors, same, similar, more}, signal) {
        const groups = authors.map((group) => ({...group,
            label: authors.length === 1 ? t("同作者", "Author") : group.name}));
        for (const [key, label, books] of [["same", t("同原作", "Original work"), same],
            ["similar", t("題材相似", "Similar"), similar]]) {
            if (books.length) groups.push({key, name: label, label, books, more: more[key]});
        }
        if (!groups.length) return discover.replaceChildren();
        const owner = window.frameElement && window.parent.CalibreImmersive?.owns(window) ? window.parent : window;
        const last = owner.history.state?.galleryLane;
        let selected = (last?.source === hub.dataset.similar &&
            groups.find((group) => (group.key || group.id) === last.key)) ||
            groups.find((group) => group.key) || groups[0];
        let offset = 6;
        const title = t("作品探索", "Discover");
        const header = el("div", "gh-explore-heading");
        const open = el("button", "gh-more", t("快速檢視", "Preview"));
        open.setAttribute("aria-haspopup", "dialog");
        const full = el("a", "gh-similar", t("找相似 ›", "Find similar ›"));
        function updateLink() {
            const url = new URL(hub.dataset.similar, location.href);
            url.searchParams.set("lane", selected.key || "authors");
            full.href = url.href;
        }
        updateLink();
        header.append(el("strong", "", title), open, full);
        function switches(onChoose) {
            const row = el("div", "gh-switches");
            row.setAttribute("role", "group");
            row.setAttribute("aria-label", title);
            groups.forEach((group) => {
                const button = el("button", "", group.label);
                button.setAttribute("aria-pressed", group === selected);
                button.onclick = () => {
                    selected = group;
                    updateLink();
                    try {
                        owner.history.replaceState({...owner.history.state, galleryLane: {
                            source: hub.dataset.similar, key: group.key || group.id
                        }}, "");
                    } catch {
                        // Rapid tab changes may hit Safari's history rate limit.
                    }
                    for (const item of row.children) item.setAttribute("aria-pressed", button === item);
                    onChoose();
                };
                row.append(button);
            });
            return row;
        }
        function previewCards() {
            discover.lastElementChild.replaceWith(cards(selected, 3));
        }
        discover.replaceChildren(header, switches(previewCards), cards(selected, 3));
        open.onclick = () => {
            const paging = new AbortController();
            const stop = () => paging.abort();
            signal.addEventListener("abort", stop, {once: true});
            const tools = el("div", "gh-filters");
            const shelf = el("div", "gh-results");
            const query = el("input");
            query.type = "search";
            query.placeholder = t("篩選已載入的書名或作者", "Filter loaded titles or authors");
            query.setAttribute("aria-label", query.placeholder);
            function select(label) {
                const field = el("select");
                field.setAttribute("aria-label", label);
                return field;
            }
            const language = select(t("語言", "Language"));
            const kind = select(t("類型", "Type"));
            const sort = select(t("排序", "Sort"));
            sort.append(new Option(t("相關性", "Relevance")), new Option(t("書名", "Title")),
                new Option(t("頁數", "Pages")));
            const density = el("button", "", t("密集", "Dense"));
            density.setAttribute("aria-pressed", "false");
            density.onclick = () => density.setAttribute("aria-pressed", shelf.classList.toggle("gh-dense"));
            tools.append(query, language, kind, sort, density);
            const status = el("span");
            status.setAttribute("role", "status");
            const next = el("button");
            const all = el("a", "", t("查看作者全部作品", "All works by this author"));
            const footer = el("div", "gh-result-info");
            footer.append(status, all, next);
            function filter() {
                const term = query.value.trim().normalize("NFKC").toLowerCase();
                const books = selected.books.filter((book) =>
                    (!language.value || book.lang === language.value) &&
                    (!kind.value || book.kind === kind.value) &&
                    [book.title, book.author].some((value) => (value || "").normalize("NFKC").toLowerCase().includes(term)));
                if (sort.selectedIndex === 1) books.sort((a, b) => a.title.localeCompare(b.title, t("zh-Hant", "en")));
                if (sort.selectedIndex === 2) books.sort((a, b) => b.pages - a.pages);
                shelf.replaceChildren(cards({...selected, books}, books.length));
                status.textContent = books.length ? books.length + " / " + selected.books.length + t(" 本已載入", " loaded") :
                    t("已載入的作品中沒有符合的項目", "No matches in loaded works");
            }
            function draw() {
                for (const [field, key, label] of [[language, "lang", t("全部語言", "All languages")],
                    [kind, "kind", t("全部類型", "All types")]]) {
                    const value = field.value;
                    const options = new Set(selected.books.map((book) => book[key]).filter(Boolean));
                    field.replaceChildren(new Option(label, ""));
                    options.forEach((item) => field.add(new Option(field === language ? languages.get(item) || item : item, item)));
                    field.value = options.has(value) ? value : "";
                    field.hidden = !options.size;
                }
                const link = authorLink(selected);
                all.hidden = !link;
                if (link) all.href = link.href;
                next.hidden = !selected.more;
                next.textContent = t("載入更多", "Load more");
                filter();
            }
            tools.oninput = filter;
            next.onclick = async () => {
                next.disabled = true;
                next.textContent = t("載入中…", "Loading…");
                try {
                    const page = await discoveryPage(offset, paging.signal);
                    if (paging.signal.aborted) return;
                    for (const group of groups.filter((g) => g.more)) {
                        const seen = new Set(group.books.map((book) => book.id));
                        group.books.push(...page[group.key].filter((book) => !seen.has(book.id)));
                        group.more = page.more[group.key];
                    }
                    offset += 24;
                    if (shelf.isConnected) draw();
                } catch {
                    next.textContent = t("重試", "Retry");
                } finally {
                    next.disabled = false;
                }
            };
            show(title, switches(() => {
                query.value = language.value = kind.value = "";
                draw();
            }), tools, shelf, footer);
            dialog.scrollTop = 0;
            draw();
            dialog.addEventListener("close", () => {
                stop();
                signal.removeEventListener("abort", stop);
                if (!signal.aborted) {
                    header.nextElementSibling.replaceWith(switches(previewCards));
                    previewCards();
                }
            }, {once: true});
        };
    }
    const source = window.CalibreReadingSource?.current(grid.dataset.bookId);
    function resolveBooks(ids) {
        const url = new URL(hub.dataset.order, location.href);
        url.searchParams.set("ids", ids.join(","));
        return get(url);
    }

    async function queue(start) {
        const {ids, label, index} = source;
        const list = el("div", "gh-queue");
        show(label || t("閱讀清單", "Reading list"), list);
        list.textContent = t("載入中…", "Loading…");
        try {
            const {items} = await resolveBooks(ids.slice(start, start + 50));
            if (!list.isConnected || !dialog.open) return;
            list.textContent = items.length ? "" : t("此段沒有可閱讀的書籍", "No readable books in this range");
            items.forEach((item) => {
                const number = ids.indexOf(item.id);
                const link = el("a");
                link.dataset.hubBook = "";
                link.href = item.gallery;
                if (number === index) link.setAttribute("aria-current", "page");
                const image = el("img");
                image.alt = "";
                image.loading = "lazy";
                image.src = item.cover;
                link.append(el("small", "", String(number + 1)), image, el("span", "", item.title));
                list.append(link);
            });
            if (start > 0) {
                const previous = el("button", "", t("前一批", "Previous"));
                previous.onclick = () => queue(start - 50);
                list.prepend(previous);
            }
            if (start + 50 < ids.length || source.hasMore) {
                const more = el("button", "", t("下一批", "Next"));
                more.onclick = () => start + 50 < ids.length ? queue(start + 50) : window.CalibreReadingSource.more();
                list.append(more);
            }
            dialog.scrollTop = 0;
            list.querySelector("[aria-current]")?.scrollIntoView({block: "center"});
        } catch {
            list.textContent = t("清單暫時無法載入", "List unavailable");
        }
    }
    hub.classList.remove("gh-from-list");
    if (source) {
        const {ids, index, label} = source;
        const back = one(".gh-back");
        back.textContent = "‹ " + (label || t("返回清單", "Back to list"));
        back.onclick = () => window.CalibreReadingSource.back();
        const list = one(".gh-list");
        list.textContent = (index + 1) + " / " + ids.length + " ⌄";
        list.setAttribute("aria-label", t("閱讀清單", "Reading list") + " " + list.textContent);
        list.onclick = () => queue(Math.floor(index / 50) * 50);
        one(".gh-order").hidden = false;
    }

    let generation = 0;
    let discovery;
    function cancelDiscovery() {
        if (!discovery) return;
        discovery.abort();
        discovery = null;
        if (dialog.open && one(".gh-results")) dialog.close();
        discover.replaceChildren();
    }
    function loadDiscovery() {
        discovery = new AbortController();
        const {signal} = discovery;
        const observer = new IntersectionObserver(async (entries) => {
            if (signal.aborted || !entries.some((entry) => entry.isIntersecting)) return;
            observer.disconnect();
            try {
                const result = await discoveryPage(0, signal);
                if (!signal.aborted) showDiscovery(result, signal);
            } catch (error) {
                if (signal.aborted || error.cause === "denied") return;
                try {
                    const result = await get(hub.dataset.related, signal);
                    if (!signal.aborted) suggest(result);
                } catch {
                    if (!signal.aborted) discover.replaceChildren();
                }
            }
        }, {rootMargin: "160px"});
        signal.addEventListener("abort", () => observer.disconnect(), {once: true});
        observer.observe(discover);
    }
    function refresh(restore) {
        cancelDiscovery();
        const ticket = ++generation;
        if (restore) {
            get(hub.dataset.status).then((state) => {
                if (ticket === generation) update(state);
            }).catch(() => {
                if (ticket === generation) one("time").textContent = t("暫時無法同步", "Sync unavailable");
            });
        }
        if (source) {
            const {ids, index} = source;
            resolveBooks(ids.slice(Math.max(0, index - 74), index + 76)).then(({items}) => {
                if (ticket !== generation) return;
                const current = items.findIndex((item) => item.id === ids[index]);
                one(".gh-order").querySelectorAll("a").forEach((link, i) => {
                    const item = current >= 0 && items[current + (i ? 1 : -1)];
                    link.hidden = !item;
                    if (item) {
                        link.href = item.gallery;
                        link.title = item.title;
                    }
                });
            }).catch(() => {
                if (ticket === generation) one(".gh-order").querySelectorAll("a").forEach((a) => a.hidden = true);
            });
        }
        // Let the existing page batch and original-image prefetch start first.
        setTimeout(() => {
            if (ticket !== generation || document.hidden || !hub.isConnected) return;
            if (hub.dataset.discovery) return loadDiscovery();
            get(hub.dataset.related).then((result) => {
                if (ticket === generation) suggest(result);
            }).catch(() => {
                if (ticket === generation) discover.replaceChildren();
            });
        }, 750);
    }
    let later = null;
    document.addEventListener("personal-shelves", (event) => {
        const active = event.detail.later.includes(Number(grid.dataset.bookId));
        if (later !== null && later !== active) refresh(true);
        later = active;
    });
    document.addEventListener("gallery-read-status", () => refresh(true));
    window.addEventListener("pageshow", (event) => refresh(event.persisted));
    window.addEventListener("calibre-comic-return", () => refresh(true));
    window.addEventListener("pagehide", () => {
        generation++;
        cancelDiscovery();
    });
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) cancelDiscovery();
        else refresh(true);
    });
}());
