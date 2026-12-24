/* The reader owns progress, navigation and prefetch. The panel only renders its current queue. */
(function () {
    "use strict";

    const get = (id) => document.getElementById("end-" + id);
    const dialog = () => document.getElementById("reader-end");
    function text(id, value) {
        get(id).textContent = value;
    }
    const label = (zh, en) => dialog().dataset.zh === "1" ? zh : en;
    const pageCount = (pages) => pages ? pages + label(" 頁", " pages") : "";

    function setWarm(status) {
        text("warm", status === "ready" ? label("首圖已預抓", "First page ready") :
            status === "pending" ? label("預抓首圖中", "Preparing first page") : "");
    }

    function showCover(cover) {
        const image = get("cover");
        image.hidden = true;
        image.removeAttribute("src");
        if (!cover) return;
        const url = document.createElement("a");
        url.href = cover;
        if (url.origin !== location.origin || !["http:", "https:"].includes(url.protocol)) return;
        image.onerror = () => {
            image.hidden = true;
        };
        image.hidden = false;
        image.src = url.href;
    }

    function open(options) {
        const panel = dialog();
        if (panel.open) return;
        const {current, items = [], index, source, read, back, gallery, more, settings} = options;
        const next = items[index + 1];
        const books = get("books");
        const toggle = get("list-toggle");

        function act(handler) {
            return () => {
                if (!panel.open) return;
                panel.close();
                handler();
            };
        }

        function expand(show) {
            toggle.setAttribute("aria-expanded", String(show));
            text("toggle-text", show ? label("收合清單", "Hide list") : label("查看清單", "View list"));
            books.hidden = !show;
            if (!show) return;
            if (!books.childElementCount) {
                items.forEach((item, i) => {
                    const row = document.createElement("button");
                    row.type = "button";
                    const title = document.createElement("span");
                    title.dir = "auto";
                    title.textContent = title.title = item.title;
                    row.append(String(i + 1), title);
                    if (i === index) {
                        row.setAttribute("aria-current", "true");
                        row.disabled = true;
                        row.append(label("目前", "Current"));
                    } else {
                        if (i === index - 1) {
                            row.id = "end-previous";
                            row.append(label("上一本", "Previous"));
                        }
                        if (i === index + 1) row.append(label("下一本", "Next"));
                        row.onclick = act(() => read(item));
                    }
                    books.append(row);
                });
            }
            const selected = books.children[index];
            if (selected) books.scrollTop = selected.offsetTop - ((books.clientHeight - selected.offsetHeight) / 2);
        }

        text("title", current.title);
        get("title").title = current.title;
        text("state", options.atEnd === false ? label("閱讀清單", "Reading list") :
            options.finished ? label("已讀完", "Finished") : label("已到末頁", "Last page"));
        text("position", (current.page ? current.page + " / " : "") + pageCount(current.pages));
        get("sync").hidden = !options.synced;
        get("favorite").replaceChildren();
        if (current.id && window.PersonalShelves) {
            get("favorite").append(window.PersonalShelves.button(current.id, "favorite"));
        }
        get("settings").hidden = !settings;
        get("settings").onclick = act(settings);
        // A queued close event can arrive after the next book action has started.
        const dismiss = act(() => options.close?.());
        get("close").onclick = dismiss;
        panel.oncancel = event => {
            event.preventDefault();
            dismiss();
        };
        get("feature").hidden = !next;
        get("empty").hidden = !!next;
        let empty = label("沒有接續的書籍。", "No more books to read.");
        if (items.length) empty = label("已到清單的最後一本。", "Last book in this list.");
        if (more) empty = label("已到本頁的最後一本。", "Last book on this page.");
        if (options.unavailable) empty = label("暫時無法取得清單，請關閉後重試。", "List unavailable. Close and try again.");
        text("empty", empty);
        get("more").hidden = !!next || !more;
        get("more").onclick = act(more);
        showCover(next?.cover);
        setWarm("off");
        if (next) {
            text("next-title", next.title);
            get("next-title").title = next.title;
            text("details", [next.author, next.language, pageCount(next.pages)].filter(Boolean).join("  ·  "));
            get("next").onclick = act(() => read(next));
        }
        get("source").hidden = !items.length;
        text("origin", source || label("閱讀清單", "Reading list"));
        text("index", (options.paginated ? label("本頁 ", "On page ") : "") + (index + 1) + " / " + items.length);
        panel.querySelector(".end-track div").style.width = (items.length ? 100 * (index + 1) / items.length : 0) + "%";
        books.replaceChildren();
        toggle.onclick = () => expand(books.hidden);
        get("back").hidden = !back;
        get("back").querySelector("span").textContent = options.backLabel || label("返回搜尋結果", "Back to results");
        get("back").onclick = act(back);
        get("gallery").onclick = act(gallery);
        panel.onwheel = (event) => event.stopPropagation();
        panel.onkeydown = (event) => {
            event.stopPropagation();
            if (event.repeat && ["Enter", " "].includes(event.key)) event.preventDefault();
        };
        panel.showModal();
        expand(!!items.length && !!options.expand);
        panel.scrollTop = 0;
    }

    window.readerEnd = {
        open, setWarm,
        isOpen: () => !!dialog()?.open,
        close: () => dialog()?.close()
    };
}());
