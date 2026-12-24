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
    async function get(url) {
        const response = await fetch(url, {cache: "no-store", priority: "low"});
        if (response.redirected || [401, 403, 404].includes(response.status)) {
            if (url === hub.dataset.status) location.reload();
            throw new Error("Gallery unavailable");
        }
        if (!response.ok) throw new Error("Gallery unavailable");
        return response.json();
    }

    const features = meta.querySelector(".gallery-summary");
    const title = one(".gh-title");
    title.prepend(toolbar.querySelector("#title"));
    const byline = el("div", "gh-byline");
    for (const [name, selector, icon] of [
        ["author", ".gallery-author dd", "pencil"],
        ["series", "[data-series-index]", "book"],
        ["publisher", ".gallery-publisher dd", "tower"]
    ]) {
        const field = features.querySelector(selector);
        if (!field) continue;
        const item = el("span", "gh-" + name);
        const glyph = el("i", "glyphicon glyphicon-" + icon);
        glyph.setAttribute("aria-hidden", "true");
        item.append(glyph);
        if (name === "series" && field.querySelector("a")) {
            const index = field.dataset.seriesIndex;
            item.append(field.querySelector("a"), t(" · 第 " + index + " 卷", " · #" + index));
        } else {
            item.append(...field.childNodes);
        }
        if (name === "series") field.remove();
        byline.append(item);
    }
    title.append(byline);
    const jacket = el("div", "gh-jacket");
    jacket.append(features.querySelector(".cover"), one(".gh-line"));
    title.before(jacket);
    const actions = el("div", "gh-buttons");
    const icon = toolbar.querySelector(".gallery-read svg")?.cloneNode(true);
    const primary = toolbar.querySelector("#readbtn") || el("a");
    const readGroup = primary.parentElement;
    primary.dataset.comicReader = "";
    primary.className = "gh-primary";
    const restart = one(".gh-restart");
    restart.before(actions);
    actions.append(primary, restart);
    const pair = toolbar.querySelector(".ps-gallery");
    if (pair) actions.append(pair);
    // Keep the original forms, permitted links and Bootstrap dropdowns intact.
    const more = toolbar.querySelector("#gallery-more")?.parentElement;
    if (more) {
        more.before(...more.querySelectorAll("#edit_book, #archived_form"));
        more.remove();
    }
    if (readGroup && !readGroup.childElementCount) readGroup.remove();
    for (const [selector, zh] of [["#add-to-shelf", "加入書架"], [".gallery-download", "下載"],
        ["#edit_book", "編輯書目"], ["#read-in-browser", "其他格式"]]) {
        const button = toolbar.querySelector(selector);
        if (!button) continue;
        const label = t(zh, button.title || button.textContent.trim());
        button.classList.add("gallery-action");
        button.setAttribute("aria-label", label);
        button.title = label;
        button.replaceChildren(button.querySelector("svg"), label);
    }
    for (const button of toolbar.querySelectorAll(".gallery-send, .gallery-listen")) button.append(button.title);
    for (const input of toolbar.querySelectorAll("#have_read_cb, #archived_cb")) {
        const read = input.id === "have_read_cb";
        const label = input.parentElement;
        label.classList.add("gallery-action");
        input.removeAttribute("aria-label");
        label.querySelector("span").remove();
        label.append(el("span", "gh-off", t(read ? "標為已讀" : "封存", input.dataset.unchecked)),
            el("span", "gh-on", t(read ? "標為未讀" : "取消封存", input.dataset.checked)));
    }
    const tools = el("div", "gh-tools");
    tools.append(toolbar, one("#gallery-tags"));
    actions.after(tools);
    const locate = one(".gh-locate");
    locate.onclick = () => grid.dispatchEvent(new Event("gallery-locate"));
    bar.querySelector("[role=group]").after(locate);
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
        one(".gh-status strong").textContent = labels[status] + (total ?
            "　" + (page || 0) + " / " + total + t(" 頁", " pp.") : page ? " · " + page : "");
        const time = one("time");
        time.textContent = when ? new Date(when).toLocaleDateString() : "";
        time.title = when ? new Date(when).toLocaleString() : "";
        one(".gh-status b").textContent = total ? value + "%" : "";
        one("progress").value = value;
        one("progress").hidden = !total;
    }
    update(JSON.parse(hub.dataset.state));
    meta.prepend(hub);
    meta.classList.add("gh-active");
    hub.hidden = false;
    window.initGalleryTags?.();
    window.initGalleryScroll?.(grid, meta, bar, t);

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

    const discover = one(".gh-discover");
    function cards(group, limit) {
        const row = el("div", "gh-cards");
        row.dataset.galleryList = "";
        row.dataset.readingOrder = group.books.map((book) => book.id).join(",");
        row.dataset.sourceLabel = group.name;
        if (group.count > group.books.length) row.dataset.partial = "";
        group.books.slice(0, limit).forEach((book) => {
            const link = el("a");
            link.href = book.url;
            link.dataset.hubBook = "";
            link.title = book.title;
            const img = el("img");
            img.loading = "lazy";
            img.fetchPriority = "low";
            img.alt = "";
            img.src = book.cover;
            const info = el("span", "", book.title);
            const state = book.later ? t("想讀", "Want to read") : labels[book.status];
            link.append(img, info, el("small", "", book.reason || state));
            row.append(link);
        });
        return row;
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
                if (group.count > group.books.length) {
                    const link = Array.from(byline.querySelectorAll(".gh-author a"))
                        .find((a) => a.pathname.split("/").filter(Boolean).pop() === String(group.id));
                    if (link) {
                        const all = el("a", "", t("查看全部", "View all"));
                        all.href = link.href;
                        h.append("　", all);
                    }
                }
                section.append(h, cards(group, group.books.length));
                return section;
            });
            show(t("更多作品", "More books"), ...sections);
        };
        discover.append(more, cards(groups[0], 3));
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
    function refresh(restore) {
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
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) refresh(true);
    });
}());
