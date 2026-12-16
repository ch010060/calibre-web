/* This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
 *    Copyright (C) 2018 OzzieIsaacs
 *
 *  This program is free software: you can redistribute it and/or modify
 *  it under the terms of the GNU General Public License as published by
 *  the Free Software Foundation, either version 3 of the License, or
 *  (at your option) any later version.
 *
 *  This program is distributed in the hope that it will be useful,
 *  but WITHOUT ANY WARRANTY; without even the implied warranty of
 *  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 *  GNU General Public License for more details.
 *
 *  You should have received a copy of the GNU General Public License
 *  along with this program. If not, see <http://www.gnu.org/licenses/>.
 */

/* global getPath */
(function mountDirectory(event) {
    "use strict";

    document.addEventListener("library-directory", mountDirectory);
    var first = document.getElementById("list");
    if (!first || first.dataset.mounted) return;
    first.dataset.mounted = "1";
    var second = document.getElementById("second");
    var rows = $("#list > .row, #second > .row").get();
    var ascending = $("#asc").data("order") === 1;
    var initial = "";

    // Keep the full ordering in memory. Filter without reading computed styles
    // between DOM writes, then move only the visible rows in two batches.
    function layoutRows() {
        var visible = rows.filter(function (row) {
            var show = !initial || row.getAttribute("data-id").charAt(0).toUpperCase() === initial;
            row.style.display = show ? "" : "none";
            return show;
        });
        var split = visible.length > 20 ? Math.ceil(visible.length / 2) : visible.length;
        var left = document.createDocumentFragment();
        var right = document.createDocumentFragment();
        visible.forEach(function (row, index) {
            (index < split ? left : right).appendChild(row);
        });
        first.appendChild(left);
        if (second) second.appendChild(right);
    }

    $("#sort_name").click(function () {
        var field = this.classList.toggle("active") ? "data-id" : "data-name";
        rows.forEach(function (row) {
            row.querySelector("a").textContent = row.getAttribute(field) || row.getAttribute("data-id");
        });
    });

    $("#asc, #desc").click(function () {
        var next = this.id === "asc";
        if (ascending === next) return;
        ascending = next;
        $("#asc, #desc").removeClass("active");
        $(this).addClass("active");

        var settings = {};
        settings[this.getAttribute("data-id")] = {dir: this.id};
        $.ajax({
            method: "post",
            contentType: "application/json; charset=utf-8",
            dataType: "json",
            url: getPath() + "/ajax/view",
            data: JSON.stringify(settings)
        });
        rows.reverse();
        layoutRows();
    });

    $("#all, .char").click(function () {
        $("#all, .char").removeClass("active");
        $(this).addClass("active");
        initial = this.id === "all" ? "" : this.textContent;
        layoutRows();
    });

    // Recreate the previous view without posting a new sort preference.
    var saved = event && event.detail;
    if (saved) {
        if (saved.sortedName) $("#sort_name").click();
        if (typeof saved.ascending === "boolean" && saved.ascending !== ascending) {
            ascending = saved.ascending;
            $("#asc").toggleClass("active", ascending);
            $("#desc").toggleClass("active", !ascending);
            rows.reverse();
            layoutRows();
        }
        if (saved.initial) {
            $(".char").filter(function () {
                return this.textContent === saved.initial;
            }).first().click();
        }
    }
})();
