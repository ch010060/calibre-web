(function () {
    "use strict";
    const dialog = document.getElementById("search-refine");
    if (!dialog) return;
    const form = dialog.querySelector("form");
    const tags = form.querySelector("#refine-tags");
    const find = form.querySelector("#find-tag");
    const series = form.elements.serie;
    const retry = form.querySelector("#retry-facets");
    const status = form.querySelector("[role=status]");
    const dense = document.getElementById("search-dense");
    const root = dense.closest(".search-results");
    const key = "search.dense." + (document.getElementById("cover-editor")?.dataset.account || "guest");
    function density(active) {
        root.classList.toggle("search-compact", active);
        dense.setAttribute("aria-pressed", String(active));
    }
    try {
        density(localStorage.getItem(key) === "1");
    } catch {
        // Storage can be unavailable in private browsing.
    }
    dense.addEventListener("click", () => {
        if (window.CoverDensity?.saving) return;
        window.CoverDensity?.close(false);
        const active = !root.classList.contains("search-compact");
        density(active);
        try {
            localStorage.setItem(key, active ? "1" : "0");
        } catch {
            // Keep this document usable.
        }
    });

    function filterTags() {
        const fold = (s) => s.normalize("NFKC").toLowerCase();
        const needle = fold(find.value.trim());
        for (const label of tags.children) label.hidden = !fold(label.textContent).includes(needle);
    }
    find.addEventListener("input", filterTags);
    function populate(data) {
        const choices = new Map(Array.from(tags.querySelectorAll("input"), (item) => [item.value, item]));
        const label = (item) => item.name + " (" + item.count + ")";
        for (const item of data.tags) {
            const prior = choices.get(item.id);
            const box = prior || document.createElement("input");
            box.type = "checkbox";
            box.name = "tag";
            box.value = item.id;
            const row = box.parentElement || document.createElement("label");
            row.replaceChildren(box, label(item));
            if (!prior) tags.append(row);
        }
        const options = new Map(Array.from(series.options, (item) => [item.value, item]));
        for (const item of data.series) {
            const option = options.get(item.id) || document.createElement("option");
            option.value = item.id;
            option.textContent = label(item);
            if (!option.parentElement) series.append(option);
        }
        filterTags();
    }
    let loading = false;
    async function facets() {
        if (!form.dataset.searchPanel || loading) return;
        loading = true;
        status.textContent = status.dataset.loading;
        retry.hidden = true;
        try {
            const response = await fetch(form.dataset.searchPanel, {cache: "no-store", redirect: "error"});
            if (response.status === 409) {
                status.textContent = status.dataset.expired;
                return;
            }
            if (!response.ok) throw new Error("Facets unavailable");
            populate(await response.json());
            form.dataset.searchPanel = "";
            status.textContent = "";
        } catch {
            status.textContent = status.dataset.failed;
            retry.hidden = false;
        } finally {
            loading = false;
        }
    }
    retry.addEventListener("click", facets);
    document.getElementById("open-refine").addEventListener("click", () => {
        form.reset();
        filterTags();
        dialog.showModal();
        facets();
    });
    dialog.querySelector(".refine-heading button").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (event) => {
        if (event.target === dialog) dialog.close();
    });
    form.addEventListener("formdata", ({formData}) => {
        for (const [name, value] of Array.from(formData)) {
            if (!value || (name === "ai_tags" && value === "1")) formData.delete(name);
        }
    });
    form.addEventListener("submit", () => dialog.close());
}());
