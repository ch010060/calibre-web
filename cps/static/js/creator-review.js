(function () {
    "use strict";

    var root = document.querySelector(".cr-root");
    var selected = root.querySelector(".cr-list [aria-current]");
    var dialog = root.querySelector(".cr-viewer");
    var image = dialog.querySelector("img");
    var list = root.querySelector(".cr-list");
    var batch = root.querySelector("#cr-batch");

    function reveal(link) {
        var row = link.parentNode;
        if (row.offsetTop < list.scrollTop || row.offsetTop + row.offsetHeight > list.scrollTop + list.clientHeight) {
            list.scrollTop = row.offsetTop - ((list.clientHeight - row.offsetHeight) / 2);
        }
    }

    if (selected) {
        reveal(selected);
    }

    if (batch) {
        var all = batch.querySelector("#cr-all");
        var button = batch.querySelector("button");
        var boxes = root.querySelectorAll("input[type=checkbox][form=cr-batch]");
        var confirmDialog = root.querySelector(".cr-confirm");
        var checked = function () {
            return root.querySelectorAll("input[type=checkbox][form=cr-batch]:checked");
        };
        var update = function () {
            var count = checked().length;
            button.disabled = count === 0;
            button.querySelector("span").textContent = count ? "（" + count + "）" : "";
            all.checked = count === boxes.length;
            all.indeterminate = count > 0 && count < boxes.length;
        };
        all.parentNode.hidden = false;
        root.addEventListener("change", function (event) {
            if (event.target === all) {
                boxes.forEach(function (box) {
                    box.checked = all.checked;
                });
            }
            update();
        });
        update();
        batch.addEventListener("submit", function (event) {
            if (confirmDialog.open || !confirmDialog.showModal) {
                return;
            }
            event.preventDefault();
            var entries = confirmDialog.querySelector("ul");
            entries.textContent = "";
            checked().forEach(function (box) {
                var row = document.createElement("li");
                var pic = box.closest(".cr-row,.cr-dense-id").querySelector(".cr-face");
                var site = document.createElement("small");
                row.className = "cr-line";
                row.appendChild(pic.cloneNode(true));
                row.appendChild(document.createTextNode(box.dataset.name));
                site.textContent = box.dataset.site;
                row.appendChild(site);
                entries.appendChild(row);
            });
            confirmDialog.showModal();
        });
    }

    root.addEventListener("click", function (event) {
        var link = event.target.closest("a.cr-zoom,a[data-person]");
        if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
            return;
        }
        if (link.dataset.person && root.dataset.tab !== "banners") {
            event.preventDefault();
            var key = link.dataset.person;
            var detail = root.querySelector("#cr-detail");
            detail.querySelectorAll("[data-info]").forEach(function (item) {
                item.hidden = item.dataset.info !== key;
            });
            list.querySelectorAll("a").forEach(function (item) {
                if (item.dataset.person === key) {
                    item.setAttribute("aria-current", "true");
                    item.parentNode.setAttribute("data-current", "");
                    reveal(item);
                } else {
                    item.removeAttribute("aria-current");
                    item.parentNode.removeAttribute("data-current");
                }
            });
            history.replaceState(history.state, "", link.pathname + link.search);
            root.querySelector("[data-density]").href = link.pathname + link.search + "&density=list";
            detail.focus({preventScroll: true});
            if (detail.offsetTop > list.parentNode.offsetTop || detail.getBoundingClientRect().top < 0) {
                detail.scrollIntoView({block: "start"});
            }
        } else if (link.classList.contains("cr-zoom") && dialog.showModal) {
            event.preventDefault();
            image.src = link.href;
            image.alt = link.querySelector("img").alt;
            dialog.showModal();
        }
    });
}());
