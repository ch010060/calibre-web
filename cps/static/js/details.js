/* This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
 *    Copyright (C) 2018 jkrehm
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

/* global _ */

$(function() {
    $("#have_read_form").ajaxForm();
});

$("#have_read_cb").on("change", function() {
    $.ajax({
        url: this.closest("form").action,
        method:"post",
        data: $(this).closest("form").serialize(),
        success: function() {
            document.dispatchEvent(new Event("gallery-read-status"));
        },
        error: function(response) {
            var data = [{type:"danger", message:response.responseText}]
            // $("#flash_success").parent().remove();
            $("#flash_danger").remove();
            $(".row-fluid.text-center").remove();
            if (!jQuery.isEmptyObject(data)) {
                $("#have_read_cb").prop("checked", !$("#have_read_cb").prop("checked"));
                if($("#bookDetailsModal").is(":visible")) {
                    data.forEach(function (item) {
                        $(".modal-header").after('<div id="flash_' + item.type +
                            '" class="text-center alert alert-' + item.type + '">' + item.message + '</div>');
                    });
                } else
                {
                    data.forEach(function (item) {
                        $(".navbar").after('<div class="row-fluid text-center" >' +
                            '<div id="flash_' + item.type + '" class="alert alert-' + item.type + '">' + item.message + '</div>' +
                            '</div>');
                    });
                }
            }
        }
    });
});

$(function() {
    $("#archived_form").ajaxForm();
});

$("#archived_cb").on("change", function() {
    $(this).closest("form").submit();
});

(function() {
    var templates = {
        add: _.template(
            $("#template-shelf-add").html()
        ),
        remove: _.template(
            $("#template-shelf-remove").html()
        )
    };

    $("#add-to-shelves, #remove-from-shelves").on("click", "[data-shelf-action]", function (e) {
        e.preventDefault();
        $.ajax({
                url: $(this).data('href'),
                method:"post",
                data: {csrf_token:$("input[name='csrf_token']").val()},
            })
            .done(function() {
                var $this = $(this);
                switch ($this.data("shelf-action")) {
                    case "add":
                        $("#remove-from-shelves").append(
                            templates.remove({
                                add: $this.data('href'),
                                remove: $this.data("remove-href"),
                                content: $("<div>").text(this.textContent).html()
                            })
                        );
                        break;
                    case "remove":
                        $("#add-to-shelves").append(
                            templates.add({
                                add: $this.data("add-href"),
                                remove: $this.data('href'),
                                content: $("<div>").text(this.textContent).html(),
                            })
                        );
                        break;
                }
                this.parentNode.removeChild(this);
            }.bind(this))
            .fail(function(xhr) {
                var $msg = $("<span/>", { "class": "text-danger"}).text(xhr.responseText);
                $("#shelf-action-status").html($msg);

                setTimeout(function() {
                    $msg.remove();
                }, 10000);
            });
    });
})();

// One floating image for the cover and all pages, including later gallery groups.
(function() {
    var cover = document.getElementById("detailcover");
    var grid = document.getElementById("thumbs-grid");
    if (!cover && !grid) return;

    var win = document.createElement("div");
    win.className = "hover-zoom-window visible";
    win.setAttribute("aria-hidden", "true");
    var active, img, pending, timer, x, y, landscape, size, space, start, end, fullSize;
    var cardWidth, offset = 16;
    var warmTimer, warmed;

    // A sustained hover predicts one neighbouring preview. Never fetch an
    // original speculatively, or compete with a pending foreground request.
    function warmNeighbour() {
        if (!active || active === cover || fullSize || pending || document.hidden ||
            !grid.contains(active) || (navigator.connection && navigator.connection.saveData)) return;
        var column = active.parentNode.nextElementSibling;
        var link = column && column.querySelector("a[data-preview-src]");
        if (!link || (warmed && !warmed.complete)) return;
        var rect = link.getBoundingClientRect();
        if (!rect.width || rect.top >= window.innerHeight || rect.bottom <= 0 ||
            rect.left >= window.innerWidth || rect.right <= 0) return;
        var src = link.getAttribute("data-preview-src");
        if (warmed && warmed.getAttribute("src") === src) return;
        warmed = new Image();
        warmed.fetchPriority = "low";
        warmed.decoding = "async";
        warmed.src = src;
    }

    function clamp(value, min, max) {
        return Math.max(min, Math.min(value, max));
    }

    function position() {
        var cursor = landscape ? y : x;
        var pos;
        if (cursor === null) {
            pos = space / 2;
        } else if (space < 0) {
            // Pan overflow across the visible part of the target. Leave a
            // small margin so both extremes are reachable before pointerleave.
            var progress = (cursor - start) / Math.max(1, end - start);
            pos = space * clamp(progress, 0, 1);
        } else if (!landscape && active !== cover) {
            // Follow the pointer horizontally while keeping the whole card clear.
            pos = Math.max(0, cursor - cardWidth - offset - size);
        } else {
            pos = cursor <= (space + size) / 2 ? cursor + offset : cursor - offset - size;
            pos = clamp(pos, 0, space);
        }
        win.style[landscape ? "top" : "left"] = Math.round(pos) + "px";
    }

    function layout() {
        if (!img || !img.naturalWidth) return;
        var vw = document.documentElement.clientWidth;
        var vh = document.documentElement.clientHeight;
        var card = active !== cover && !fullSize ? active.getBoundingClientRect() : null;
        cardWidth = card ? card.width : 0;
        landscape = img.naturalWidth > img.naturalHeight;
        var scale = landscape ? vw / img.naturalWidth : vh / img.naturalHeight;
        if (x === null) {
            // A tap has no hover movement to reveal overflow.
            scale = Math.min(vw / img.naturalWidth, vh / img.naturalHeight);
        } else if (!fullSize) {
            if (!landscape) {
                scale = Math.min(scale, vw * 0.55 / img.naturalWidth);
            } else if (vw >= 2 * vh) {
                scale = Math.min(scale, vh * 0.7 / img.naturalHeight);
            }
            if (card) {
                // Size once per card, not per pointer move. At the left edge
                // allow overlap with this card only, never the next column.
                var available = card.left - offset;
                if (available < card.width) available = card.right;
                scale = Math.min(scale, Math.floor(available) / img.naturalWidth);
            }
        }
        var w = Math.round(img.naturalWidth * scale);
        var h = Math.round(img.naturalHeight * scale);
        win.style.width = w + "px";
        win.style.height = h + "px";
        var left = card && landscape ? Math.max(0, card.left - offset - w) : (vw - w) / 2;
        win.style.left = Math.round(left) + "px";
        win.style.top = Math.round((vh - h) / 2) + "px";
        var extent = landscape ? vh : vw;
        size = landscape ? h : w;
        space = extent - size;
        if (space < 0) {
            var rect = active.getBoundingClientRect();
            start = Math.max(0, landscape ? rect.top : rect.left) + 4;
            end = Math.min(extent, landscape ? rect.bottom : rect.right) - 4;
        }
        position();
    }

    function cancelPending() {
        if (!pending) return;
        pending.onload = pending.onerror = null;
        pending.removeAttribute("src");
        pending = null;
    }

    function hide() {
        if (!active) return;
        active.classList.remove("preview-active");
        active = null;
        clearTimeout(timer);
        clearTimeout(warmTimer);
        cancelPending();
        if (img) {
            img.onload = img.onerror = null;
            if (img.parentNode) win.removeChild(img);
            img.removeAttribute("src");
            img = null;
        }
        if (win.parentNode) win.parentNode.removeChild(win);
        window.removeEventListener("scroll", hide, true);
        window.removeEventListener("resize", layout);
        window.removeEventListener("blur", hide);
        document.removeEventListener("keydown", onPreviewKey);
        document.removeEventListener("keyup", onPreviewKey);
        document.removeEventListener("click", dismiss, true);
    }

    function dismiss(e) {
        if (e.target !== cover) hide();
    }

    // Keep the displayed image in place until its replacement has decoded.
    function loadPreview(src, fallback) {
        if (pending && pending.getAttribute("src") === src) return;
        cancelPending();
        var reuse = warmed && warmed.getAttribute("src") === src &&
            (!warmed.complete || warmed.naturalWidth);
        var next = reuse ? warmed : new Image();
        if (reuse) warmed = null;
        pending = next;
        next.alt = "";
        next.decoding = "async";
        function display() {
            if (pending !== next) return;
            if (!document.body.contains(active)) return hide();
            pending = null;
            next.onload = next.onerror = null;
            if (img) {
                // Keep the existing box: thumbnail dimensions are rounded to whole pixels.
                win.replaceChild(next, img);
                img = next;
                if (landscape !== (img.naturalWidth > img.naturalHeight)) layout();
                return;
            }
            win.appendChild(next);
            img = next;
            if (active !== cover) active.classList.add("preview-active");
            layout();
            document.body.appendChild(win);
            if (active !== cover && !fullSize) warmTimer = setTimeout(warmNeighbour, 250);
        }
        function failed() {
            if (pending !== next) return;
            cancelPending();
            if (img) return;
            if (fallback) loadPreview(fallback);
            else hide();
        }
        next.onload = function() {
            if (fallback && next.decode) next.decode().then(display, failed);
            else display();
        };
        next.onerror = failed;
        if (!reuse) next.src = src;
        else if (next.complete) next.onload();
    }

    function updatePageSource() {
        var preview = active.getAttribute("data-preview-src");
        var original = active.getAttribute("data-original-src");
        // A loaded original can also serve the smaller view on Shift release.
        if (img && (!fullSize || img.getAttribute("src") === original)) {
            cancelPending();
        } else if (fullSize && original) {
            loadPreview(original, preview);
        } else {
            loadPreview(preview);
        }
    }

    function onPreviewKey(e) {
        if (e.key === "Escape" && e.type === "keydown") return hide();
        if (e.key !== "Shift" || x === null || fullSize === e.shiftKey) return;
        fullSize = e.shiftKey;
        layout();
        if (active !== cover && !timer) updatePageSource();
    }

    function show(target, src, e) {
        hide();
        active = target;
        x = e ? e.clientX : null;
        y = e ? e.clientY : null;
        fullSize = !!(e && e.shiftKey);
        window.addEventListener("resize", layout);
        window.addEventListener("blur", hide);
        document.addEventListener("keydown", onPreviewKey);
        document.addEventListener("keyup", onPreviewKey);
        document.addEventListener("click", dismiss, true);

        function load() {
            timer = null;
            if (!document.body.contains(target)) return hide();
            window.addEventListener("scroll", hide, true);
            if (target === cover) loadPreview(src);
            else updatePageSource();
        }
        // Do not request a large image for every page crossed by the pointer.
        if (target === cover) load();
        else timer = setTimeout(load, 150);
    }

    function move(e) {
        if (active !== this) return;
        if (win.parentNode && (landscape ? y === e.clientY : x === e.clientX)) return;
        x = e.clientX;
        y = e.clientY;
        if (win.parentNode) position();
    }

    if (grid) {
        var pointer = window.PointerEvent ? "pointer" : "mouse";
        var selector = "a[data-preview-src]";
        $(grid).on(pointer + "enter", selector, function(e) {
            if (e.pointerType === "touch" || e.buttons) return;
            show(this, this.getAttribute("data-preview-src"), e);
        }).on(pointer + "move", selector, move).on(pointer + "leave", selector, hide);
    }

    if (cover) {
        var src = cover.getAttribute('data-original-src') || cover.getAttribute('src');
        if ("ontouchstart" in window || navigator.maxTouchPoints > 0) {
            // Preserve the cover's tap toggle. Page taps always open the reader.
            cover.addEventListener("click", function(e) {
                e.preventDefault();
                e.stopPropagation();
                if (active === cover) hide();
                else show(cover, src);
            }, true);
        } else {
            cover.addEventListener("mouseenter", function(e) {
                show(cover, src, e);
            });
            cover.addEventListener("mousemove", move);
            cover.addEventListener("mouseleave", function() {
                // A thumbnail pointerenter can precede the cover's mouseleave.
                if (active === cover) hide();
            });
        }
    }
    $(grid || cover).closest(".modal").one("hide.bs.modal", hide);
})();

// Intercept "Read in Browser" links and open reader in an overlay iframe,
// requesting fullscreen within the same user gesture to satisfy browser policies.
(function(){
    function isModifiedClick(e){
        return e.which === 2 || e.button === 1 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey;
    }
    function isReadHref(href){
        try { return typeof href === 'string' && href.indexOf('/read/') === 0 || href.indexOf(window.location.origin + '/read/') === 0; } catch(_){ return false; }
    }
    function requestFS(el){
        if (!el) return false;
        try {
            // Prefer requesting on the documentElement for better compatibility
            var docEl = document.documentElement;
            var reqEl = (docEl.requestFullscreen || docEl.webkitRequestFullscreen || docEl.mozRequestFullScreen || docEl.msRequestFullscreen) ? docEl : el;
            var req = reqEl.requestFullscreen || reqEl.webkitRequestFullscreen || reqEl.mozRequestFullScreen || reqEl.msRequestFullscreen;
            if (typeof req === 'function') {
                try { el.setAttribute('tabindex','-1'); el.focus(); } catch(_){}
                var r = req.call(reqEl, { navigationUI: 'hide' });
                // Keep the viewport-sized overlay if the browser denies fullscreen.
                if (r && typeof r.catch === "function") r.catch(function() {});
                return true;
            }
        } catch(_){}
        return false;
    }
    function exitFS(){
        try {
            if (!document.fullscreenElement && !document.webkitFullscreenElement &&
                !document.mozFullScreenElement && !document.msFullscreenElement) return;
            var ex = document.exitFullscreen || document.webkitExitFullscreen || document.mozCancelFullScreen || document.msExitFullscreen;
            if (typeof ex === "function") {
                var result = ex.call(document);
                if (result && typeof result.catch === "function") result.catch(function() {});
            }
        } catch(_){}
    }
    function openReaderOverlay(url){
        var overlay = document.createElement('div');
        overlay.className = 'reader-overlay';
        var iframe = document.createElement('iframe');
        iframe.className = 'reader-frame';
        iframe.setAttribute('allowfullscreen', '');
        iframe.setAttribute('allow', 'fullscreen');
        iframe.src = url;
        var close = document.createElement('button');
        close.className = 'reader-close';
        close.setAttribute('aria-label', 'Close');
        close.textContent = '×';
        overlay.appendChild(iframe);
        overlay.appendChild(close);
        document.body.appendChild(overlay);
        // Request fullscreen immediately while still in the same user gesture
        requestFS(overlay);

        var popped = false;
        function cleanup(){
            try { exitFS(); } catch(_){}
            try { window.removeEventListener('keydown', onKey, true); } catch(_){}
            try { window.removeEventListener('popstate', onPop, true); } catch(_){}
            if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
        }
        function closeOverlay(pushBack){
            cleanup();
            if (pushBack && !popped) {
                try { popped = true; history.back(); } catch(_){}
            }
        }
        function onKey(e){ if (e.key === 'Escape' || e.keyCode === 27) closeOverlay(true); }
        function onPop(){ closeOverlay(false); }

        window.addEventListener('keydown', onKey, true);
        try { history.pushState({ readerOverlay: true }, '', '#reader'); } catch(_){}
        window.addEventListener('popstate', onPop, true);
        close.addEventListener('click', function(e){ e.preventDefault(); closeOverlay(true); });

        try { iframe.focus(); } catch(_){}
    }

    function clickHandler(e){
        // The delegated listener runs on document. Use the actual link it
        // passed in, and keep gallery page links as direct navigation.
        var a = this;
        if (a.hasAttribute("data-preview-src") || a.hasAttribute("data-comic-reader")) return;
        var href = a && a.getAttribute('href');
        if (!href) return;
        // Normalize href
        try { if (href.indexOf('http') === 0) href = new URL(href).pathname + new URL(href).search; } catch(_){ }
        if (!isReadHref(href) || isModifiedClick(e) || a.getAttribute('target') === '_blank') return;
        e.preventDefault();
        e.stopPropagation();
        if (typeof e.stopImmediatePropagation === 'function') e.stopImmediatePropagation();
        openReaderOverlay(a.href);
    }

    // Delegate clicks for both single and dropdown read links
    document.addEventListener('click', function(e){
        var t = e.target;
        if (!t) return;
        // bubble up to anchor
        while (t && t !== document && t.tagName !== 'A') t = t.parentNode;
        if (!t || t.tagName !== 'A') return;
        var href = t.getAttribute('href') || '';
        if (!href) return;
        if (isReadHref(href)) {
            clickHandler.call(t, e);
        }
    }, true);
})();
