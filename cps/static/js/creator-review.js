(function () {
    "use strict";

    var root = document.querySelector(".cr-root");
    var selected = root.querySelector(".cr-list [aria-current]");
    var dialog = root.querySelector("dialog");
    var image = dialog.querySelector("img");

    if (selected) {
        var list = selected.parentNode;
        list.scrollTop = selected.offsetTop - ((list.clientHeight - selected.offsetHeight) / 2);
        list.scrollLeft = selected.offsetLeft - ((list.clientWidth - selected.offsetWidth) / 2);
    }

    root.addEventListener("click", function (event) {
        var link = event.target.closest(".cr-zoom");
        if (!link || !dialog.showModal || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
            return;
        }
        event.preventDefault();
        image.src = link.href;
        image.alt = link.querySelector("img").alt;
        dialog.showModal();
    });
}());
