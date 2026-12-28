/* Manual shelf sort links write the order. Only follow explicit read-only links. */
(function () {
    "use strict";
    const grid = document.querySelector(".manual-shelf #row-grid");
    const pager = document.querySelector(".pagination[data-shelf]");
    const account = document.getElementById("cover-editor")?.dataset.account;
    if (!grid || !pager || !account || !window.bookStream) return;
    const pane = grid.closest(".col-sm-10");
    let stream;

    function describe(nav, rows, url) {
        const {page, total, size, prev, next} = nav.dataset;
        return {number: Number(page), size: Number(size), total: Number(total), prev, next,
            nav: nav.cloneNode(true), rows, url};
    }
    async function load(url, signal) {
        const response = await fetch(url, {signal, cache: "no-store", redirect: "error",
            priority: "low", headers: {"X-Library-Prefetch": "page"}});
        if (!response.ok) return;
        const template = document.createElement("template");
        template.innerHTML = await response.text();
        const doc = template.content;
        const nav = doc.querySelector(".pagination[data-shelf]");
        const rows = doc.getElementById("row-list");
        const books = doc.querySelector(".manual-shelf #row-grid");
        if (!books || !rows || nav?.dataset.shelf !== pager.dataset.shelf ||
            doc.getElementById("cover-editor")?.dataset.account !== account) return;
        rows.remove();
        const page = describe(nav, rows, url);
        page.cards = Array.from(books.children);
        for (const image of books.querySelectorAll("img")) {
            image.loading = "lazy";
            image.setAttribute("fetchpriority", "low");
        }
        return page;
    }
    function activate(page) {
        pager.replaceChildren(...page.nav.cloneNode(true).childNodes);
        pager.dataset.page = page.number;
        pager.dataset.next = page.next || "";
        pager.dataset.prev = page.prev || "";
        document.getElementById("row-list").replaceWith(page.rows);
    }
    function start() {
        stream?.dispose(true);
        stream = null;
        if (!grid.offsetWidth) return;
        const initial = describe(pager, document.getElementById("row-list"), location.href);
        stream = window.bookStream({grid, pane, account, initial, load, activate, onExtend: window.resetJackets});
    }
    document.getElementById("list-button")?.addEventListener("click", start);
    document.getElementById("grid-button")?.addEventListener("click", start);
    window.addEventListener("library-continuous", start);
    start();
}());
