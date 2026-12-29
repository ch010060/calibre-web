/* eslint-env es6 */
/* Keep the requesting document alive across gallery and reader navigation. */
(function () {
    "use strict";
    const config = document.currentScript.dataset;
    // Interactive thumbnails can precede window.load by seconds on slow links.
    if (window.frameElement) {
        window.parent.CalibreImmersive?.bindGallery?.(document);
        return;
    }
    const root = document.documentElement;
    const request = root.requestFullscreen || root.webkitRequestFullscreen;
    if (window !== window.top || !request || !window.HTMLDialogElement?.prototype.showModal ||
        !(document.fullscreenEnabled || document.webkitFullscreenEnabled)) return;

    const session = performance.timeOrigin;
    const display = window.matchMedia("(display-mode: fullscreen)");
    const label = config.label || "Comic Reader";
    const dialog = document.createElement("dialog");
    dialog.id = "comic-immersive";
    dialog.setAttribute("aria-label", label);
    let enabled = config.auto === "1";
    let gallery, reader;
    const anchors = new Map();
    let entry = 0;
    let owned = false;
    let fallback = false;
    let pending = false;
    let showTitle = false;
    let returning = false;
    let opener;

    // A reader opened normally while disabled may enable the setting and
    // return to a cached list. Only newer saves in this tab supersede the HTML.
    window.addEventListener("pageshow", (event) => {
        if (!event.persisted) return;
        try {
            const saved = JSON.parse(sessionStorage.getItem("comic-fullscreen:" + config.account));
            if (saved?.time > session) enabled = saved.value === 1;
        } catch {
            // Storage is optional.
        }
    });

    function native() {
        return document.fullscreenElement || document.webkitFullscreenElement;
    }

    function notify() {
        if (!reader) return;
        const child = reader.contentWindow;
        if (reader.contentDocument) child.dispatchEvent(new child.Event("calibre-immersive-change"));
    }

    function changed() {
        if (!native() && !pending) owned = false;
        if (!display.matches || native()) showTitle = false;
        // WebKit can promote the root above a dialog opened during the transition.
        if (native() === root && dialog.open && !dialog.contains(document.elementFromPoint(innerWidth / 2, innerHeight / 2))) {
            dialog.close();
            dialog.showModal();
            (reader || gallery)?.focus({preventScroll: true});
        }
        notify();
    }

    function exit() {
        fallback = false;
        if (owned && native() === root) {
            owned = false;
            const leave = document.exitFullscreen || document.webkitExitFullscreen;
            Promise.resolve(leave.call(document)).catch(changed);
        }
        notify();
    }

    async function enter() {
        if (pending || native() || display.matches) return;
        pending = true;
        owned = true;
        try {
            await request.call(root, {navigationUI: "hide"});
        } catch (error) {
            owned = false;
            fallback = dialog.open;
        } finally {
            pending = false;
            // Back can finish before the browser grants the reader's request.
            if (!reader) exit();
            changed();
        }
    }

    function back(steps = 1) {
        if (!returning && dialog.open) {
            returning = true;
            history.go(-steps);
        }
    }

    window.CalibreImmersive = {
        owns: (child) => child === reader?.contentWindow || child === gallery?.contentWindow,
        active: () => !!(fallback || pending || native() || (display.matches && !showTitle)),
        toggle() {
            if (fallback || native()) {
                exit();
            } else if (display.matches) {
                showTitle = !showTitle;
                notify();
            } else {
                enter();
            }
        },
        bindGallery,
        continueReading(child, url, galleryUrl) {
            const state = history.state?.comicImmersive;
            if (state?.session !== session || reader?.contentWindow !== child) return false;
            const next = new URL(url, location.href);
            const detail = new URL(galleryUrl, location.href);
            const id = next.pathname.match(/\/read\/(\d+)\/cb[zrt]\/?$/i)?.[1];
            if (!id || next.origin !== location.origin || detail.origin !== location.origin ||
                detail.pathname.match(/\/book\/(\d+)\/?$/)?.[1] !== id) return false;
            // Replace only the reader; avoid loading a hidden gallery (and
            // starting its prefetch) for every book we pass through.
            const updated = {...state, reader: next.href, detail: detail.href};
            history.replaceState({comicImmersive: updated}, "", next.href);
            render(updated);
            return true;
        },
        openGallery(child, url) {
            const state = history.state?.comicImmersive;
            if (state?.session !== session || reader?.contentWindow !== child) return false;
            const detail = new URL(url, location.href);
            if (detail.origin !== location.origin || !/\/book\/\d+\/?$/.test(detail.pathname)) return false;
            if (state.gallery) {
                back();
            } else {
                child.CalibreReadingSource?.rememberGallery(false);
                const updated = {session, entry: state.entry, gallery: detail.href, reader: null};
                history.replaceState({comicImmersive: updated}, "", detail.href);
                render(updated);
            }
            return true;
        },
        consumeJump(child) {
            const state = history.state?.comicImmersive;
            if (reader?.contentWindow !== child || state?.session !== session || !state.reader) return;
            const url = new URL(state.reader);
            url.searchParams.delete("p");
            url.searchParams.delete("favorite");
            history.replaceState({comicImmersive: {...state, reader: url.href}}, "", url);
        },
        preference(account, value) {
            if (String(account) === config.account) enabled = value === 1;
        },
        back
    };
    document.addEventListener("fullscreenchange", changed);
    document.addEventListener("webkitfullscreenchange", changed);
    display.addEventListener("change", changed);
    dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        back();
    });

    function galleryKey(event) {
        if (event.key === "Escape" && !event.defaultPrevented && !event.repeat &&
            !event.currentTarget.querySelector("dialog[open], .modal.in, .dropdown.open")) {
            event.preventDefault();
            back();
        }
    }

    function bindGallery(doc) {
        if (doc !== gallery?.contentDocument || doc.location.pathname !== new URL(gallery.src).pathname) return;
        doc.addEventListener("click", click);
        doc.addEventListener("keydown", galleryKey);
        const search = doc.querySelector("form[role=search]");
        if (search) search.target = "_top";
        doc.documentElement.classList.add("comic-embedded");
        const link = doc.querySelector(".plexBack a");
        if (link) {
            link.parentNode.classList.remove("noBack");
            link.removeAttribute("aria-disabled");
            link.href = opener;
        }
    }

    function create(view, url) {
        const frame = document.createElement("iframe");
        frame.dataset.view = view;
        frame.title = label;
        frame.src = url;
        frame.addEventListener("load", () => {
            const doc = frame.contentDocument;
            if (!doc || doc.location.pathname !== new URL(url).pathname) {
                // Authentication redirects and other full navigations belong at top level.
                location.replace(doc ? doc.location.href : url);
                return;
            }
            if (view === "gallery") bindGallery(doc);
        });
        dialog.append(frame);
        return frame;
    }

    function refresh(target) {
        target.dispatchEvent(new target.Event("calibre-comic-return"));
        target.PersonalShelves?.refresh();
    }

    function render(state) {
        returning = false;
        const closedReader = reader && reader.src !== state?.reader;
        if (closedReader) {
            reader.remove();
            reader = null;
        }
        if (gallery && gallery.src !== state?.gallery) {
            // Back/Escape has already changed history.state. Snapshot the
            // outgoing frame by its own entry, without retaining its document.
            if (gallery.capturePosition) {
                anchors.set(gallery.entry, gallery.capturePosition());
                if (anchors.size > 50) anchors.delete(anchors.keys().next().value);
            }
            gallery.remove();
            gallery = null;
        }
        if (!state) {
            dialog.close();
            dialog.remove();
            exit();
            refresh(window);
            return;
        }
        if (!state.reader && closedReader) exit();
        if (!dialog.open) document.body.append(dialog);
        // Start the selected gallery's navigation before showModal forces layout.
        if (state.gallery && !gallery && !state.reader) {
            gallery = create("gallery", state.gallery);
            gallery.entry = state.entry;
            if (anchors.has(state.entry)) {
                gallery.savedPosition = JSON.parse(anchors.get(state.entry));
                anchors.delete(state.entry);
            }
        }
        if (gallery) gallery.hidden = !!state.reader;
        if (!dialog.open) dialog.showModal();
        if (state.reader && !reader) {
            reader = create("reader", state.reader);
            if (state.detail) reader.dataset.detail = state.detail;
        }
        (reader || gallery).focus({preventScroll: true});
        if (closedReader && !reader && gallery?.contentDocument) refresh(gallery.contentWindow);
    }

    function click(event) {
        const link = event.target.closest("a[href]");
        if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
            event.shiftKey || event.altKey || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
        const child = link.ownerDocument !== document;
        if (child && link.closest(".plexBack")) {
            event.preventDefault();
            back();
            return;
        }
        const url = new URL(link.href);
        if (url.origin !== location.origin) return;
        const read = /\/read\/\d+\/cb[zrt]\/?$/i.test(url.pathname);
        const book = /\/book\/\d+\/?$/.test(url.pathname) && (child ? link.hasAttribute("data-hub-book") :
            link.closest("[data-comic-gallery], #personal-home, .ph-sheet, .ph-list, #favorite-gallery"));
        if (!book && !read) {
            // A Bootstrap tooltip decorates a real link. Navigating the iframe
            // first would load the same document again in create()'s fallback.
            if (child && !link.getAttribute("href").startsWith("#") && (!link.dataset.toggle || link.dataset.toggle === "tooltip") &&
                !/\/download\//.test(url.pathname)) {
                event.preventDefault();
                const depth = history.state?.comicImmersive?.depth || 1;
                if (document.body.classList.contains("personal_home") && opener?.split("#")[0] === url.href &&
                    depth < history.length) {
                    back(depth);
                } else {
                    location.assign(link.href);
                }
            }
            return;
        }
        if (!child && (!enabled || dialog.open)) return;
        event.preventDefault();
        if (link.dataset.target === "#bookDetailsModal") event.stopPropagation();
        if (!child) {
            opener = location.href;
            showTitle = false;
        }
        if (read && enabled) enter();
        // Related galleries each push a new entry. Home returns past all of them.
        const depth = child ? (history.state?.comicImmersive?.depth || 1) + 1 : 1;
        const state = {session, depth, entry: ++entry, gallery: book ? url.href : gallery?.src, reader: read ? url.href : null};
        history.pushState({comicImmersive: state}, "", url.href);
        render(state);
        // Overlap the selected cover with the gallery document, never a hover or a cancelled tap.
        const src = book && link.querySelector("img")?.currentSrc;
        if (src && !navigator.connection?.saveData) {
            const cover = new URL(src);
            const prefix = url.pathname.replace(/\/book\/(\d+)\/?$/, "/cover/$1/");
            if (cover.origin === url.origin && cover.searchParams.get("c") &&
                (cover.pathname === prefix + "sm" || cover.pathname === prefix + "md")) {
                cover.pathname = prefix + "lg";
                const image = new Image();
                image.fetchPriority = "high";
                image.src = cover.href;
            }
        }
    }

    // Bootstrap delegates modal clicks to document. Other clicks bubble normally
    // so NF-5 cancellation, long press and thumbnail position handlers run first.
    document.addEventListener("click", (event) => {
        if (event.target.closest("a[data-target=\"#bookDetailsModal\"]")) click(event);
    }, true);
    document.addEventListener("click", click);
    window.addEventListener("popstate", (event) => {
        let state = event.state?.comicImmersive;
        if (state?.session === session && !state.reader && reader?.dataset.detail) {
            // The gallery entry predates a book switch. Reuse its history
            // slot so Back from the new gallery still reaches the list.
            state = {...state, gallery: reader.dataset.detail};
            reader.contentWindow.CalibreReadingSource?.rememberGallery(true);
            history.replaceState({comicImmersive: state}, "", state.gallery);
        }
        if (state?.session === session) render(state);
        else if (dialog.open) render(null);
    });
}());
