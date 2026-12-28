/*
 * kthoom.js
 *
 * Licensed under the MIT License
 *
 * Copyright(c) 2011 Google Inc.
 * Copyright(c) 2011 antimatter15
*/

/* Reference Documentation:

  * Web Workers: http://www.whatwg.org/specs/web-workers/current-work/
  * Web Workers in Mozilla: https://developer.mozilla.org/En/Using_web_workers
  * File API (FileReader): http://www.w3.org/TR/FileAPI/
  * Typed Arrays: http://www.khronos.org/registry/typedarray/specs/latest/#6

*/
/* eslint-env es6 */
/* global createReaderLens */
/* global createPageFavorites, createReaderPreferences, createReaderDevice, updateArrows */
/* global screenfull, opera, loadArchiveFormats, archiveOpenFile */
/* global createPageQueue, createReaderNavigation, createReaderToolbar, createSpreadControls, spreadIndices, normalizeCacheMiB, ZipStream, calibre, setBookmark */
/* exported init, imageFiles, getSafeCanvasLimits, applyCanvasBackingSize, recordRenderSample,
            onPageCommitted, renderThumbnailFromImageFile, applyLightSharpen, applyAutoContrast, applyAutoLevels */


if (window.opera) {
    window.console.log = function(str) {
        opera.postError(str);
    };
}

var kthoom;

// gets the element with the given id
function getElem(id) {
    if (document.documentElement.querySelector) {
        // querySelector lookup
        return document.body.querySelector("#" + id);
    }
    // getElementById lookup
    return document.getElementById(id);
}

if (typeof window.kthoom === "undefined" ) {
    kthoom = {};
}

// key codes
kthoom.Key = {
    ESCAPE: 27,
    SPACE: 32,
    LEFT: 37,
    UP: 38,
    RIGHT: 39,
    DOWN: 40,
    A: 65, B: 66, C: 67, D: 68, E: 69, F: 70, G: 71, H: 72, I: 73, J: 74, K: 75, L: 76, M: 77,
    N: 78, O: 79, P: 80, Q: 81, R: 82, S: 83, T: 84, U: 85, V: 86, W: 87, X: 88, Y: 89, Z: 90,
    QUESTION_MARK: 191,
    LEFT_SQUARE_BRACKET: 219,
    RIGHT_SQUARE_BRACKET: 221
};

// global variables
var totalImages = 0;
var currentImage = 0;
var savedPage = -1;
var readerProgress;
var imageFiles = [];
var pageQueue = null;
var readerNavigation;
var readerToolbar;
var readerSpreads;
var pageFavorites;
var pageSlots = [];
var prevScrollPosition = 0;
let readingPoint;
let readerLeft;
var thumbnailReady = [];

var settings = {
    hflip: false,
    vflip: false,
    rotateTimes: 0,
    fitMode: kthoom.Key.B,
    theme: "light",
    direction: 0, // 0 = Left to Right, 1 = Right to Left
    scrollbar: 1, // 0 = Hide Scrollbar, 1 = Show Scrollbar
    arrow: 1, // 0 = Hide Arrow, 1 = Show Arrow
    wheelflip: 0, // 0 = Disable wheel flip, 1 = Enable wheel flip
    autoClose: 0, // 0 stay, 1 return, 2 panel, 3 next book
    autoFullscreen: 0, // 0 = Disabled, 1 = Enabled (attempt fullscreen on open)
    pageDisplay: 0, // 0 = Single Page, 1 = Long Strip, 2 = Two Pages
    descreen: true,
    resampling: "auto",
    prefetch: 5, // number of pages to prefetch ahead
    cacheMiB: 0,
    upscaleMode: 'best', // 'best' | 'ai' (legacy crisp/smooth/sharpened map to best)
    dipMode: 'disabled' // 'disabled' | 'autocontrast' | 'autolevels'
};

var KTHOOM_CANVAS_EDGE_LIMIT = 8192;
var KTHOOM_CANVAS_PIXEL_LIMIT = 16777216; // ~16MP
var kthoomCanvasLimits = null;

var kthoomRenderStats = {
    workerCount: 0,
    budgetSkips: 0,
    objectUrlsCreated: 0,
    objectUrlsRevoked: 0,
    imageBitmapsOpened: 0,
    imageBitmapsClosed: 0,
    prefetchPrepared: 0,
    prefetchUsed: 0,
    prefetchStale: 0,
    prefetchEvicted: 0,
    workerFallbacks: 0,
    filterFallbacks: 0,
    commits: 0,
    renderSamples: [],
    lastRender: null,
    safeCanvasLimits: null
};

window.__kthoomRenderStats = kthoomRenderStats;

function normalizeUpscaleMode(mode) {
    return mode === 'ai' ? 'ai' : 'best';
}

function normalizeUpscaleControls() {
    var $inputs = $("input[name=upscaleMode]");
    if (!$inputs.length) return;
    var $container = $inputs.first().closest(".inputs");
    if (!$container.length) return;

    $container.find("input[name=upscaleMode]").each(function() {
        var value = normalizeUpscaleMode(this.value);
        if (value !== this.value) {
            $(this).closest("label").remove();
        }
    });

    if (!$container.find("input[name=upscaleMode][value=best]").length) {
        $container.prepend('<label><input type="radio" name="upscaleMode" value="best" /> Best Algorithm</label>');
    }
    if (!$container.find("input[name=upscaleMode][value=ai]").length) {
        $container.append('<label><input type="radio" name="upscaleMode" value="ai" /> AI Upscale</label>');
    }
}

function isLikelyIOSWebKit() {
    var ua = navigator.userAgent || "";
    return /iPad|iPhone|iPod/.test(ua) ||
        (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

function getSafeCanvasLimits() {
    if (kthoomCanvasLimits) return kthoomCanvasLimits;
    var edge = isLikelyIOSWebKit() ? 4096 : KTHOOM_CANVAS_EDGE_LIMIT;
    var pixels = Math.min(KTHOOM_CANVAS_PIXEL_LIMIT, edge * edge);
    kthoomCanvasLimits = {
        edge: edge,
        pixels: pixels,
        source: isLikelyIOSWebKit() ? 'ios-conservative' : 'default-conservative'
    };
    kthoomRenderStats.safeCanvasLimits = kthoomCanvasLimits;
    return kthoomCanvasLimits;
}

function applyCanvasBackingSize(canvas, size, dpr, metadata, timing) {
    var start = performance.now();
    canvas.width = size.width;
    canvas.height = size.height;
    canvas.style.width = size.width / dpr + "px";
    canvas.style.height = size.height / dpr + "px";
    Object.assign(metadata, {
        targetW: size.width / dpr, targetH: size.height / dpr,
        backingW: size.width, backingH: size.height,
        desiredDpr: dpr, effectiveDpr: dpr, cssTargetClamped: size.limited,
        renderedAt: Date.now()
    });
    canvas.__kthoomRender = metadata;
    timing.allocationMs = performance.now() - start;
}

function recordRenderSample(sample) {
    kthoomRenderStats.lastRender = sample;
    kthoomRenderStats.renderSamples.push(sample);
    if (kthoomRenderStats.renderSamples.length > 300) {
        kthoomRenderStats.renderSamples.splice(0, kthoomRenderStats.renderSamples.length - 300);
    }
}

function closeImageBitmap(bitmap) {
    if (bitmap && typeof bitmap.close === 'function') {
        try {
            bitmap.close();
            kthoomRenderStats.imageBitmapsClosed++;
        } catch (_) {}
    }
}

var readerPreferences;

kthoom.saveSettings = function() {
    settings.upscaleMode = normalizeUpscaleMode(settings.upscaleMode);
    if (readerPreferences) return readerPreferences.save();
    // Anonymous readers have no account to sync with.
    try {
        localStorage.kthoomSettings = JSON.stringify(settings);
    } catch (err) {
        // Reading still works if storage is disabled.
    }
};

kthoom.loadSettings = function() {
    if (calibre.readerPreferences) {
        readerPreferences = createReaderPreferences(calibre.readerPreferences, calibre.readerVisit, settings, function(sameLayout) {
            updatePage(false, sameLayout && savedPage === currentImage);
            updateArrows();
        });
        kthoom.setSettings();
        return;
    }
    window.readerDevice = createReaderDevice();
    try {
        if (!localStorage.kthoomSettings) {
            return;
        }

        $.extend(settings, JSON.parse(localStorage.kthoomSettings));
        settings.cacheMiB = normalizeCacheMiB(settings.cacheMiB);
        settings.upscaleMode = normalizeUpscaleMode(settings.upscaleMode);

        kthoom.setSettings();
    } catch (err) {
        alert("Error load settings");
    }
};

kthoom.setSettings = function() {
    kthoom.syncReaderWheel(getElem("mainContent"));
    normalizeUpscaleControls();
    settings.upscaleMode = normalizeUpscaleMode(settings.upscaleMode);
    // Set settings control values
    $("#cacheMiB").val(settings.cacheMiB);
    $.each(settings, function(key, value) {
        if (typeof value === "boolean") {
            $("input[name=" + key + "]").prop("checked", value);
        } else {
            $("input[name=" + key + "]").val([value]);
        }
    });
};

function createBlobFromArray(array, mimeType) {
    var offset = 0; // array.byteOffset;
    var len = array.byteLength;
    var blob;

    // Blob constructor, see http://dev.w3.org/2006/webapi/FileAPI/#dfn-Blob.
    if (typeof Blob === "function") {
        blob = new Blob([array], {type: mimeType});
    } else {
        throw "Browser support for Blobs is missing.";
    }

    if (blob.slice) {
        return blob.slice(offset, offset + len, mimeType);
    } else {
        throw "Browser support for Blobs is missing.";
    }
}

function canUseImageBitmap(mimeType) {
    return typeof createImageBitmap === "function" && mimeType !== "image/svg+xml";
}

function ensureImageFileURL(imageFile) {
    if (!imageFile) return null;
    if (imageFile.dataURI) return imageFile.dataURI;
    if (!imageFile.blob) return null;

    if ((typeof URL !== "function" && typeof URL !== "object") ||
        typeof URL.createObjectURL !== "function") {
        throw "Browser support for Object URLs is missing";
    }

    imageFile.dataURI = URL.createObjectURL(imageFile.blob);
    kthoomRenderStats.objectUrlsCreated++;
    return imageFile.dataURI;
}

function releaseImageFileData(imageFile) {
    if (!imageFile) return;
    try {
        if (typeof imageFile.dataURI === 'string' && imageFile.dataURI.indexOf('blob:') === 0) {
            URL.revokeObjectURL(imageFile.dataURI);
            kthoomRenderStats.objectUrlsRevoked++;
        }
    } catch (e) {}
    imageFile.dataURI = null;
    imageFile.blob = null;
}

var createURLFromArray = function(array, mimeType) {
    var blob;

    if (mimeType === "image/xml+svg") {
        var xmlStr = new TextDecoder("utf-8").decode(array);
        return "data:image/svg+xml;UTF-8," + encodeURIComponent(xmlStr);
    }

    blob = createBlobFromArray(array, mimeType);

    if ((typeof URL !== "function" && typeof URL !== "object") ||
        typeof URL.createObjectURL !== "function") {
        throw "Browser support for Object URLs is missing";
    }

    var objectUrl = URL.createObjectURL(blob);
    kthoomRenderStats.objectUrlsCreated++;
    return objectUrl;
};


// Stores an image filename plus a Blob or object URL for deferred decoding.
kthoom.ImageFile = function(file) {
    this.filename = file.filename;
    var fileExtension = file.filename.split(".").pop().toLowerCase();
    switch (fileExtension) {
        case "jpg":
        case "jpeg":
            this.mimeType = "image/jpeg";
            break;
        case "png":
            this.mimeType = "image/png";
            break;
        case "gif":
            this.mimeType = "image/gif";
            break;
        case "svg":
            this.mimeType = "image/svg+xml";
            break;
        case "webp":
            this.mimeType = "image/webp";
            break;
        case "avif":
            this.mimeType = "image/avif";
            break;
        default:
            this.mimeType = undefined;
            break;
    }

    // Reset mime type for special files originating from Apple devices
    // This folder may contain files having image extensions (for example .jpg) but those files are not actual images
    // Trying to view these files cause corrupted/empty pages in the comic reader and files should be ignored
    if (this.filename.indexOf("__MACOSX") !== -1) {
        this.mimeType = undefined;
    }

    if ( this.mimeType !== undefined) {
        if (canUseImageBitmap(this.mimeType)) {
            this.blob = createBlobFromArray(file.fileData, this.mimeType);
            this.dataURI = null;
        } else {
            this.blob = null;
            this.dataURI = createURLFromArray(file.fileData, this.mimeType);
        }
    }
    // Release original ArrayBuffer reference to allow GC
    try { file.fileData = null; } catch (e) {}
};

function initProgressClick() {
    $("#progress").on("click", function(event) {
        if (!totalImages) return;
        const rect = this.getBoundingClientRect();
        const ratio = (event.clientX - rect.left) / rect.width;
        const rate = settings.direction === 0 ? ratio : 1 - ratio;
        readerNavigation.jump(Math.max(1, Math.ceil(rate * totalImages)));
    });
}

let hideControlsTimer;
let readerTour;

function mountReaderTour() {
    const button = getElem("reader-help");
    const zh = getElem("operation-tour").dataset.zh === "1";
    const content = getElem("mainContent");
    readerTour = window.CalibreTour.mount({
        kind: "reader", button,
        steps: () => {
            const touch = window.matchMedia("(pointer: coarse)").matches;
            const rotated = settings.pageDisplay !== 1;
            const vertical = rotated && settings.rotateTimes % 2 === 1;
            const reversed = rotated && settings.rotateTimes >= 2;
            return [
                {
                    target: content, zones: true, vertical, rtl: Boolean(settings.direction) !== reversed,
                    title: zh ? "點一下中央，叫出工具列" : "Tap the center for controls",
                    text: vertical ?
                        (zh ? "書頁已旋轉。點上方或下方翻頁，點中央切換工具列。" : "The page is rotated. Tap the top or bottom to turn, and the center for controls.") : touch ?
                        (zh ? "再點一次就能收起。點兩側或左右滑動都能翻頁。" : "Tap again to hide. Tap either side or swipe to turn pages.") :
                        (zh ? "再點一次就能收起。點兩側翻頁，滑鼠移到上、下緣也能叫出工具列。" : "Click again to hide. Click either side to turn pages, or move to the top or bottom edge for controls.")
                },
                {
                    target: document.querySelector(".reader-modes"),
                    title: zh ? "選擇閱讀版面" : "Choose a layout",
                    text: zh ? "單頁看細節，雙頁看跨頁構圖。切換到「長條」即可上下捲動。" :
                        "Choose one page, a two-page spread or a long strip for vertical scrolling."
                },
                {
                    target: getElem("reader-timeline"),
                    title: zh ? "快速跳到指定頁" : "Jump to a page",
                    text: zh ? "拖曳進度條預覽，放開就能跳頁。點上方頁碼，也可以直接輸入頁數。" :
                        "Drag to preview and release to jump. Tap the page number at the top to type a page."
                },
                {
                    target: button,
                    title: zh ? "隨時重看操作教學" : "Replay these tips",
                    text: zh ? "平常開書會直接顯示漫畫。想複習時，點畫面中央，再點上方的問號。" :
                        "Books open with controls hidden. Tap the center, then the question mark to see these tips again."
                }
            ];
        },
        onStep: (index) => {
            if (getElem("sidebar").classList.contains("open")) getElem("slider").click();
            clearTimeout(hideControlsTimer);
            getElem("titlebar").classList.toggle("controls-visible", index > 0);
        },
        onClose: () => {
            getElem("titlebar").classList.remove("controls-visible");
            content.focus({preventScroll: true});
        }
    });
}

function toggleReaderControls(show) {
    if (readerTour?.active()) return;
    clearTimeout(hideControlsTimer);
    const bar = getElem("titlebar");
    const visible = typeof show === "boolean" ? show : !bar.classList.contains("controls-visible");
    bar.classList.toggle("controls-visible", visible);
    if (visible && !readerNavigation.active() && !readerToolbar.active() && !readerSpreads.active()) {
        hideControlsTimer = setTimeout(() => toggleReaderControls(false), 2400);
    }
    return true;
}

function openPages(entries) {
    totalImages = entries.length;
    if (!totalImages) {
        document.getElementById("reader-retry").hidden = false;
        return;
    }
    if (calibre.readerPreferences && calibre.progressBase && calibre.progressRevision) {
        readerProgress = createReaderProgress(calibre);
    }
    currentImage = Math.max(0, Math.min(totalImages - 1, currentImage));
    imageFiles = new Array(totalImages);
    thumbnailReady = new Array(totalImages);
    const thumbs = document.createDocumentFragment();
    const pages = document.createDocumentFragment();
    for (let i = 0; i < totalImages; i++) {
        const li = document.createElement("li");
        li.innerHTML = "<a data-page='" + (i + 1) + "'><img width='160' height='200' alt='' fetchpriority='low'><span>" + (i + 1) + "</span></a>";
        thumbs.appendChild(li);
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = 1;
        canvas.className = "mainImage hide";
        canvas.dataset.page = i;
        canvas.style.height = innerHeight + "px";
        pages.appendChild(canvas);
        pageSlots.push(canvas);
    }
    document.getElementById("thumbnails").appendChild(thumbs);
    document.getElementById("mainContent").appendChild(pages);
    function start() {
        pageQueue = createPageQueue(entries, pageSlots);
        updatePage();
    }
    if (calibre.pageFavorites) {
        pageFavorites = createPageFavorites(calibre.pageFavorites, entries, pageSlots);
        const favorite = new URLSearchParams(location.search).get("favorite");
        const ready = pageFavorites.load();
        if (favorite !== null) {
            // Never commit or bookmark the previous position before resolving the saved page.
            ready.then(() => {
                const index = pageFavorites.find(favorite);
                if (!Number.isInteger(index)) {
                    pageFavorites.unavailable();
                    return;
                }
                currentImage = index;
                start();
            });
            return;
        }
    }
    start();
}

function tryServerComicFallback() {
    const base = calibre.comicPageUrl;
    function getPage(i, signal) {
        return fetch(base + i, {signal}).then((response) => response.json());
    }
    getPage(0).then((first) => {
        if (!Number.isInteger(first.last) || first.last < 0) throw new Error("Invalid page count");
        const entries = Array.from({length: first.last + 1}, (_, index) => ({
            server: true,
            readData: function(cb, signal) {
                const page = index === 0 && first ? Promise.resolve(first) : getPage(index, signal);
                if (index === 0) first = null;
                page.then((data) => cb({filename: data.name, dataURI: data.content}),
                    (error) => cb(null, error));
            }
        }));
        openPages(entries);
    }).catch(() => openPages([]));
}

// libunrar can list a RAR5 archive and still abort while inflating an image.
// After the first failure use the server for the remaining raster images.
function addRarFallback(entries) {
    let useServer = false;
    entries.forEach((entry, index) => {
        // SVG is supported only by the browser. Keep its original reader.
        if (/\.svg$/i.test(entry.name)) return;
        const localRead = entry.readData;
        entry.readData = function(cb, signal) {
            function fromServer() {
                if (signal && signal.aborted) return cb(null, new Error("Cancelled"));
                fetch(calibre.comicPageUrl + index, {
                    signal,
                    headers: {"X-Comic-Entry": encodeURIComponent(entry.name)}
                }).then((response) => {
                    if (!response.ok || !/^image\//i.test(response.headers.get("Content-Type"))) {
                        throw new Error("Page unavailable");
                    }
                    return response.arrayBuffer();
                }).then((data) => cb(data), (error) => cb(null, error));
            }
            if (useServer) return fromServer();
            localRead.call(entry, (data, error) => {
                if (data && !error) return cb(data);
                useServer = true;
                fromServer();
            }, signal);
        };
    });
}

function loadFromArrayBuffer(ab) {
    const ext = calibre.archiveType.toLowerCase();
    const formats = {cbz: "zip", cbr: "rar", cbt: "tar"};
    const needed = formats[ext] ? [formats[ext]] : ["rar", "zip", "tar"];
    loadArchiveFormats(needed, function() {
        archiveOpenFile(ab, function(archive) {
            if (!archive) {
                if (ext === "cbr" || ext === "rar") tryServerComicFallback();
                else openPages([]);
                return;
            }
            const collator = new Intl.Collator("en", {numeric: true, sensitivity: "base"});
            const entries = archive.entries.filter((entry) =>
                !/(^|[/\\])(__MACOSX[/\\]|\._)/i.test(entry.name) &&
                /\.(jpe?g|gif|png|webp|avif|svg)$/i.test(entry.name))
                .sort((a, b) => collator.compare(a.name, b.name));
            if (ext === "cbr" || ext === "rar") addRarFallback(entries);
            openPages(entries);
        });
    });
}

var activeThumbnail = null;
function scrollTocToActive(opening) {
    $(".page").text((currentImage + 1) + "/" + totalImages);
    const li = document.getElementById("thumbnails").children[currentImage];
    if (!li) return;
    // A redraw of the same page must not undo a manual scroll in the TOC.
    if (!opening && activeThumbnail === li.firstElementChild) return;
    if (activeThumbnail !== li.firstElementChild) {
        if (activeThumbnail) activeThumbnail.classList.remove("active");
        activeThumbnail = li.firstElementChild;
        activeThumbnail.classList.add("active");
    }
    if (document.getElementById("sidebar").classList.contains("open")) {
        document.getElementById("tocView").scrollTop = li.offsetTop;
    }
}

function updatePage(persist = true, preserveOffset = false) {
    setTheme();
    $("#left, #right").toggle(!!settings.arrow);
    kthoom.setSettings();
    readerToolbar.sync();
    readerSpreads.sync();
    if (persist) kthoom.saveSettings();
    pageDisplayUpdate(preserveOffset);
}

// One in-flight save, plus the last committed spread. Never replay a draft
// over another reader's changes without an explicit choice.
function createReaderProgress(config) {
    const account = config.readerPreferences.account;
    const revision = config.progressRevision;
    const key = ["comic-draft", account, config.bookId, config.archiveType, revision].join(":");
    const node = getElem("progress-sync");
    const zh = node.dataset.zh === "1";
    const keep = getElem("progress-keep");
    const remote = getElem("progress-remote");
    const retry = getElem("progress-retry");
    const url = new URL(location.href);
    let base = config.progressBase;
    let visit = config.readerVisit;
    let draftVersion;
    let sequence = 0;
    let pending, conflict, sending;
    let busy = false;
    // Positions sync immediately. Only actually observed pages qualify for completion.
    const seen = new Set();
    let observedLast = false;
    let atEnd = false;
    let exitTimer;
    let afterSave;
    let finished = false;
    let sync;
    let first = true;

    function cancelExit() {
        clearTimeout(exitTimer);
        exitTimer = null;
        afterSave = null;
    }

    function exitWhenSaved() {
        if (!exitTimer || busy || pending || conflict || !node.hidden) return;
        const action = afterSave;
        cancelExit();
        if (!document.hidden && readerAtEnd()) action(finished);
    }

    function remember() {
        try {
            if (pending) sessionStorage.setItem(key, JSON.stringify({...pending, time: Date.now()}));
            else sessionStorage.removeItem(key);
        } catch {
            // Storage may be disabled. Live sync remains available.
        }
    }

    function notice(other) {
        cancelExit();
        conflict = other;
        const msg = other ?
            (zh ? `其他視窗或裝置已讀到第 ${other.page} 頁` : `Another reader is on page ${other.page}`) :
            (zh ? "進度尚未同步，請確認連線和登入狀態。" : "Progress not synced. Check connection and sign-in.");
        node.querySelector("span").textContent = msg;
        keep.hidden = remote.hidden = !other;
        retry.hidden = !!other;
        node.hidden = false;
        remember();
    }

    try {
        const draft = JSON.parse(sessionStorage.getItem(key));
        if (draft && !url.searchParams.has("p") && !url.searchParams.has("favorite") &&
            Date.now() - draft.time < 86400000 && draft.total === totalImages &&
            Number.isInteger(draft.bookmark) && draft.bookmark >= 0 && draft.bookmark < totalImages) {
            const prior = currentImage;
            draftVersion = draft.visit + ":" + draft.sequence;
            currentImage = draft.bookmark;
            if (draft.seen) {
                const pages = JSON.parse(draft.seen);
                for (const page of pages) {
                    if (Number.isInteger(page) && page >= 1 && page <= totalImages) seen.add(page);
                }
                observedLast = seen.has(totalImages);
                atEnd = draft.finished === 1;
            }
            if (base !== draft.base && !base.startsWith(draft.visit + ":") && prior !== currentImage) {
                notice({base, visit, page: prior + 1});
            }
        }
    } catch {
        // Use the server bookmark if the draft is unreadable.
    }

    function post(item, signal) {
        const body = new URLSearchParams({...item, account, revision,
            csrf_token: document.querySelector("input[name=csrf_token]").value});
        return fetch(config.bookmarkUrl, {method: "POST", body, signal, keepalive: true, redirect: "error"});
    }

    async function send() {
        if (busy || !pending || conflict) return;
        busy = true;
        const item = pending;
        sending = item;
        try {
            sync = new AbortController();
            const response = await post(item, sync.signal);
            if (response.status === 409) {
                const latest = await response.json();
                // On reload the previous document can finish saving our draft after HTML generation.
                if (item.sequence === 1 && pending === item && latest.base === draftVersion &&
                    latest.page === item.bookmark + 1) {
                    base = latest.base;
                    queue();
                } else {
                    notice(latest);
                }
                return;
            }
            if (response.status !== 201) throw Error();
            if (response.headers.get("X-Comic-Finished") === "1") finished = true;
            base = item.visit + ":" + item.sequence;
            for (const page of JSON.parse(item.seen)) seen.delete(page);
            if (pending === item) pending = null;
            else pending.base = base;
            node.hidden = true;
            remember();
        } catch {
            notice(null);
        } finally {
            sending = null;
            busy = false;
            if (pending && pending !== item && node.hidden) send();
            exitWhenSaved();
        }
    }

    function queue() {
        pending = {base, visit, sequence: ++sequence, bookmark: savedPage,
            total: totalImages, seen: JSON.stringify(Array.from(seen)), finished: atEnd ? 1 : 0};
        if (conflict || document.hidden || !node.hidden) remember();
        if (node.hidden) send();
    }

    async function resume() {
        if (busy || document.hidden || savedPage < 0) return;
        if (pending && !conflict) return send();
        busy = true;
        try {
            const endpoint = new URL(config.bookmarkUrl, location.href);
            endpoint.search = new URLSearchParams({account, revision});
            sync = new AbortController();
            const response = await fetch(endpoint, {cache: "no-store", redirect: "error", signal: sync.signal});
            if (!response.ok) throw Error();
            const latest = await response.json();
            if (latest.base !== base) {
                if (latest.page !== savedPage + 1) notice(latest);
                else {
                    base = latest.base;
                    visit = latest.visit;
                    finished = false;
                    conflict = pending = null;
                    atEnd = false;
                    observedLast = false;
                    seen.clear();
                    remember();
                }
            }
            if (!conflict) node.hidden = true;
        } catch {
            if (!conflict) notice(null);
        } finally {
            busy = false;
            send();
            exitWhenSaved();
        }
    }

    keep.onclick = () => {
        base = conflict.base;
        visit = conflict.visit;
        conflict = null;
        node.hidden = true;
        queue();
    };
    remote.onclick = () => {
        seen.clear();
        pending = null;
        remember();
        location.reload();
    };
    retry.onclick = resume;
    window.addEventListener("online", resume);
    function leaving() {
        cancelExit();
        if (seen.size && savedPage >= 0 &&
            (!pending || pending.seen !== JSON.stringify(Array.from(seen)))) queue();
        remember();
    }

    window.addEventListener("pagehide", () => {
        leaving();
        // A document can disappear before a queued write gets its turn.
        if (pending && busy && pending !== sending && !conflict && node.hidden) post(pending).catch(() => {});
    });
    document.addEventListener("visibilitychange", () => document.hidden ? leaving() : resume());
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) resume();
    });
    function checkEnd() {
        if (document.hidden || !currentSpreadIncludesLastPage()) return;
        if (!readerAtEnd()) {
            cancelExit();
            return;
        }
        if (!atEnd && observedLast) {
            atEnd = true;
            queue();
        }
    }
    getElem("mainContent").addEventListener("scroll", checkEnd, {passive: true});
    return {
        observe(page) {
            if (seen.size < 4096) seen.add(page);
            if (page === totalImages) observedLast = true;
            if (atEnd && readerAtEnd()) queue();
            else if (page === totalImages) checkEnd();
        },
        exit(action) {
            if (exitTimer || conflict || !node.hidden) return;
            checkEnd();
            afterSave = action;
            // Never let a delayed response dismiss a reader the user returned to.
            exitTimer = setTimeout(() => {
                sync?.abort();
                notice(null);
            }, 2500);
            exitWhenSaved();
        },
        commit() {
            cancelExit();
            if (!currentSpreadIncludesLastPage()) atEnd = false;
            if (first && (url.searchParams.has("p") || url.searchParams.has("favorite"))) {
                url.searchParams.delete("p");
                url.searchParams.delete("favorite");
                try {
                    history.replaceState(history.state, "", url);
                    immersiveReaderHost()?.consumeJump?.(window);
                } catch {
                    // Sandboxed frames may refuse history changes.
                }
            }
            first = false;
            queue();
            checkEnd();
        }
    };
}

// Retain the point under the viewport center even when an intermediate
// orientation fits the whole page and clamps the scroll offset to zero.
function rememberReadingPoint(content) {
    const readerWidth = content.clientWidth;
    const readerHeight = content.clientHeight;
    const box = pageSlots[currentImage].getBoundingClientRect();
    const offset = content.getBoundingClientRect().top - box.top;
    // The preceding strip canvas may change height after commit. Its scroll
    // adjustment must not erase a coordinate clamped on the other axis.
    const width = settings.pageDisplay === 1 ? box.width : content.scrollWidth;
    // A landscape page may be paired with a much taller portrait page.
    const height = settings.pageDisplay === 1 ? box.height : content.scrollHeight;
    const y = offset > 1 && height ? (offset + (readerHeight / 2)) / height : 0;
    const x = content.scrollLeft > 0 && width ? (content.scrollLeft + (readerWidth / 2)) / width : 0;
    readingPoint = {
        page: currentImage, mode: settings.pageDisplay,
        y: readingPoint && height <= readerHeight ? readingPoint.y : y,
        x: readingPoint && width <= readerWidth ? readingPoint.x : x
    };
}

// Reading state belongs to the visible page, never to a cancelled request.
function onPageCommitted(fromScroll, point) {
    // The first layout can re-commit the same bitmap during a long press.
    if (savedPage !== currentImage) window.readerLens?.close();
    point = readerNavigation.commit(currentImage) || point;
    const content = getElem("mainContent");
    if (point && point.page === currentImage && point.mode === settings.pageDisplay) {
        const box = pageSlots[currentImage].getBoundingClientRect();
        const top = box.top - content.getBoundingClientRect().top + content.scrollTop;
        const height = settings.pageDisplay === 1 ? box.height : content.scrollHeight;
        const offset = (point.y * height) - (content.clientHeight / 2);
        content.scrollTop = top + Math.max(0, Math.min(height - 2, offset));
        const width = settings.pageDisplay === 1 ? box.width : content.scrollWidth;
        content.scrollLeft = Math.max(0, (point.x * width) - (content.clientWidth / 2));
        prevScrollPosition = content.scrollTop;
        readingPoint = point;
    } else {
        if (!fromScroll) scrollCurrentImageIntoView();
        readingPoint = null;
        if (fromScroll) rememberReadingPoint(content);
    }
    readerLeft = content.scrollLeft;
    updateProgress(100);
    window.readerContinuity?.commit();
    if (!readerTour && window.CalibreTour) mountReaderTour();
    if (pageFavorites) pageFavorites.commit(kthoomRenderStats.displayed);
    // In a strip the bottom scroll event can precede the final canvas commit.
    if (currentSpreadIncludesLastPage()) calibre.reachedEnd?.();
    scrollTocToActive();
    if (savedPage !== currentImage) {
        savedPage = currentImage;
        if (readerProgress) {
            readerProgress.commit();
            return;
        }
        setBookmark();
    }
}

function setTheme() {
    $("body").toggleClass("dark-theme", settings.theme === "dark");
	$("#mainContent").toggleClass("disabled-scrollbar", settings.scrollbar === 0);
}

function pageDisplayUpdate(preserveOffset = false) {
    if (pageQueue) pageQueue.request(preserveOffset);
}

function getSpreadIndices(idx) {
    if (settings.pageDisplay !== 2) return [idx];
    return spreadIndices(idx, totalImages, readerSpreads.rule(), settings.direction);
}

function currentSpreadIncludesLastPage() {
    if (totalImages <= 0) return false;
    if (settings.pageDisplay !== 2) return currentImage >= totalImages - 1;
    return getSpreadIndices(currentImage).indexOf(totalImages - 1) !== -1;
}

function rememberGalleryModal() {
    try {
        const launch = JSON.parse(sessionStorage.getItem("comic-modal-launch"));
        if (!launch) return;
        sessionStorage.removeItem("comic-modal-launch");
        if (launch.reader === location.href && launch.source === document.referrer &&
            launch.book === getElem("closeTab").href) {
            history.replaceState(Object.assign({}, history.state, {comicModal: launch.book}), "");
        }
    } catch (error) {
        // Private browsing may disallow tab storage.
    }
}

// frameElement is null for a top-level page or a cross-origin parent.
function immersiveReaderHost() {
    const host = window.frameElement && window.parent.CalibreImmersive;
    return host?.owns?.(window) ? host : null;
}

function closeReaderWindow() {
    const host = immersiveReaderHost();
    if (host) {
        host.back();
        return;
    }
    const gallery = getElem("closeTab");
    // Use Back only for a visit from this book. Direct links and new tabs
    // must stay open and must never send the reader to an arbitrary referrer.
    const source = document.referrer && new URL(document.referrer);
    const fromModal = history.state && history.state.comicModal === gallery.href;
    const fromHome = [gallery.dataset.home, gallery.dataset.history].some(
        path => path && source && new URL(path, location.href).href === source.href);
    if (window.history.length > 1 && source && source.origin === location.origin &&
        (source.pathname === gallery.pathname || fromModal || fromHome)) {
        window.history.back();
    } else {
        window.CalibreReadingSource?.rememberGallery(false);
        window.location.replace(gallery.href);
    }
}

window.addEventListener("pagehide", function() {
    if (savedPage < 0) return;
    try {
        sessionStorage.setItem("comic-page:" + calibre.bookId, String(savedPage + 1));
    } catch (error) {
        // The gallery marker is optional when storage is disabled.
    }
});

function updateProgress(loadPercentage, statusText) {
    if (settings.direction === 0) {
        $("#progress .bar-read")
            .removeClass("from-right")
            .addClass("from-left");
        $("#progress .bar-load")
            .removeClass("from-right")
            .addClass("from-left");
    } else {
        $("#progress .bar-read")
            .removeClass("from-left")
            .addClass("from-right");
        $("#progress .bar-load")
            .removeClass("from-left")
            .addClass("from-right");
    }

    // Set the load/unzip progress if it's passed in
    if (loadPercentage) {
        $("#progress .bar-load").css({ width: loadPercentage + "%" });
        if (statusText && loadPercentage < 100) {
            $("#progress .load").text(statusText);
        }

        if (loadPercentage === 100) {
            $("#progress")
                .removeClass("loading")
                .find(".load").text("");
        }
    }
    // Set page progress bar
    const progress = totalImages ? Math.round((currentImage + 1) / totalImages * 100) : 0;
    $("#progress").attr("aria-valuenow", progress);
    $("#progress .bar-read").css({width: progress + "%"});
    if (totalImages) {
        const pages = getSpreadIndices(currentImage);
        const label = pages.map((index) => index + 1).join("–") + " / " + totalImages;
        getElem("reader-page").textContent = label;
    }
}

function setThumbnailFromDecodedImage(pageIndex, img, cleanupImage) {
    try {
        var tw = 160;
        var th = Math.max(1, Math.round(img.height * (tw / Math.max(1, img.width))));
        var tcanvas = document.createElement('canvas');
        tcanvas.width = tw;
        tcanvas.height = th;
        var tx = tcanvas.getContext('2d');
        try { tx.imageSmoothingEnabled = true; tx.imageSmoothingQuality = 'high'; } catch(_) {}
        tx.drawImage(img, 0, 0, tw, th);
        var thumbURL = tcanvas.toDataURL('image/jpeg', 0.7);
        var $thumbImg = $("#thumbnails a[data-page='" + (pageIndex + 1) + "'] img");
        if ($thumbImg.length) $thumbImg.attr('src', thumbURL);
        thumbnailReady[pageIndex] = true;
    } finally {
        if (typeof cleanupImage === 'function') {
            try { cleanupImage(); } catch(_) {}
        }
    }
}

function renderThumbnailFromImageFile(imageFile, pageIndex, done, isCurrent) {
    function finish() {
        releaseImageFileData(imageFile);
        if (typeof done === 'function') done();
    }
    function loadViaImage() {
        var src;
        try {
            src = ensureImageFileURL(imageFile);
        } catch(_) {
            finish();
            return;
        }
        if (!src) {
            finish();
            return;
        }
        var img = new Image();
        img.onload = function() {
            try {
                if (isCurrent()) setThumbnailFromDecodedImage(pageIndex, img);
            } catch (error) {
                // Leave thumbnailReady unset so the queue skips this broken thumbnail.
            } finally {
                finish();
            }
        };
        img.onerror = finish;
        img.src = src;
    }

    if (imageFile && imageFile.blob && canUseImageBitmap(imageFile.mimeType)) {
        createImageBitmap(imageFile.blob).then(function(bitmap) {
            kthoomRenderStats.imageBitmapsOpened++;
            if (!isCurrent()) {
                closeImageBitmap(bitmap);
                finish();
                return;
            }
            setThumbnailFromDecodedImage(pageIndex, bitmap, function() {
                closeImageBitmap(bitmap);
            });
            finish();
        }).catch(loadViaImage);
    } else {
        loadViaImage();
    }
}

// Lightweight unsharp mask (single pass sharpen kernel). Skips very large canvases.
function applyLightSharpen(canvas) {
    var MAX_PIXELS = 8 * 1024 * 1024; // ~8MP safeguard
    var w = canvas.width, h = canvas.height;
    if (w * h > MAX_PIXELS) return;
    var ctx = canvas.getContext('2d', { willReadFrequently: true }) || canvas.getContext('2d');
    var src = ctx.getImageData(0, 0, w, h);
    var dst = ctx.createImageData(w, h);
    var s = src.data, d = dst.data;
    // 3x3 sharpen kernel
    var k = [ 0,-1, 0,
             -1, 5,-1,
              0,-1, 0];
    var idx = 0;
    for (var y = 0; y < h; y++) {
        for (var x = 0; x < w; x++, idx += 4) {
            var r=0,g=0,b=0;
            var i = 0;
            for (var ky=-1; ky<=1; ky++) {
                var yy = Math.min(h-1, Math.max(0, y+ky));
                for (var kx=-1; kx<=1; kx++, i++) {
                    var xx = Math.min(w-1, Math.max(0, x+kx));
                    var si = (yy*w+xx)*4;
                    var kv = k[i];
                    r += s[si  ] * kv;
                    g += s[si+1] * kv;
                    b += s[si+2] * kv;
                }
            }
            d[idx  ] = Math.max(0, Math.min(255, r));
            d[idx+1] = Math.max(0, Math.min(255, g));
            d[idx+2] = Math.max(0, Math.min(255, b));
            d[idx+3] = s[idx+3];
        }
    }
    ctx.putImageData(dst, 0, 0);
}

// Auto-contrast using per-channel percentile stretch
function applyAutoContrast(canvas) {
    var MAX_PIXELS = 8 * 1024 * 1024; // ~8MP safeguard
    var w = canvas.width, h = canvas.height;
    if (w * h > MAX_PIXELS) return;
    var ctx = canvas.getContext('2d', { willReadFrequently: true }) || canvas.getContext('2d');
    var img = ctx.getImageData(0, 0, w, h);
    var d = img.data;
    var histR = new Uint32Array(256), histG = new Uint32Array(256), histB = new Uint32Array(256);
    var len = d.length;
    for (var i = 0; i < len; i += 4) {
        histR[d[i]]++;
        histG[d[i+1]]++;
        histB[d[i+2]]++;
    }
    function bounds(hist) {
        var total = w * h;
        var clip = Math.max(1, Math.floor(total * 0.005)); // 0.5% per tail
        var lo = 0, hi = 255, acc = 0;
        while (lo < 255 && (acc + hist[lo]) < clip) { acc += hist[lo++]; }
        acc = 0;
        while (hi > 0 && (acc + hist[hi]) < clip) { acc += hist[hi--]; }
        if (hi <= lo + 1) { lo = Math.max(0, lo-1); hi = Math.min(255, hi+1); }
        return [lo, hi];
    }
    var br = bounds(histR), bg = bounds(histG), bb = bounds(histB);
    var sr = 255 / Math.max(1, (br[1] - br[0]));
    var sg = 255 / Math.max(1, (bg[1] - bg[0]));
    var sb = 255 / Math.max(1, (bb[1] - bb[0]));
    for (var j = 0; j < len; j += 4) {
        var r = (d[j]   - br[0]) * sr;   d[j]   = r < 0 ? 0 : r > 255 ? 255 : r|0;
        var g = (d[j+1] - bg[0]) * sg;   d[j+1] = g < 0 ? 0 : g > 255 ? 255 : g|0;
        var b = (d[j+2] - bb[0]) * sb;   d[j+2] = b < 0 ? 0 : b > 255 ? 255 : b|0;
    }
    ctx.putImageData(img, 0, 0);
}

// Auto-levels using simple per-channel min/max stretch (no clipping)
function applyAutoLevels(canvas) {
    var MAX_PIXELS = 8 * 1024 * 1024; // ~8MP safeguard
    var w = canvas.width, h = canvas.height;
    if (w * h > MAX_PIXELS) return;
    var ctx = canvas.getContext('2d', { willReadFrequently: true }) || canvas.getContext('2d');
    var img = ctx.getImageData(0, 0, w, h);
    var d = img.data;
    var minR=255, minG=255, minB=255, maxR=0, maxG=0, maxB=0;
    for (var i=0;i<d.length;i+=4){
        const r=d[i], g=d[i+1], b=d[i+2];
        if (r<minR) minR=r; if (r>maxR) maxR=r;
        if (g<minG) minG=g; if (g>maxG) maxG=g;
        if (b<minB) minB=b; if (b>maxB) maxB=b;
    }
    var sr = 255 / Math.max(1, (maxR - minR));
    var sg = 255 / Math.max(1, (maxG - minG));
    var sb = 255 / Math.max(1, (maxB - minB));
    for (var j=0;j<d.length;j+=4){
        var r=(d[j]-minR)*sr;   d[j]  = r<0?0:r>255?255:r|0;
        var g=(d[j+1]-minG)*sg; d[j+1]= g<0?0:g>255?255:g|0;
        var b=(d[j+2]-minB)*sb; d[j+2]= b<0?0:b>255?255:b|0;
    }
    ctx.putImageData(img,0,0);
}

function showLeftPage(repeat) {
    if (settings.direction === 0) {
        showPrevPage();
    } else {
        showNextPage(repeat);
    }
}

function showRightPage(repeat) {
    if (settings.direction === 0) {
        showNextPage(repeat);
    } else {
        showPrevPage();
    }
}

function showPrevPage() {
    if (!pageQueue) return;
    const first = getSpreadIndices(currentImage)[0];
    if (first === 0) return;
    currentImage = getSpreadIndices(first - 1)[0];
    pageDisplayUpdate();
}

function atScrollEnd(content) {
    // scrollTop can be fractional while scrollHeight and clientHeight are rounded.
    return content.clientHeight > 0 && content.scrollHeight - content.scrollTop - content.clientHeight <= 1;
}

function readerAtEnd() {
    return currentSpreadIncludesLastPage() && kthoomRenderStats.committedPage === currentImage &&
        kthoomRenderStats.displayed.includes(totalImages - 1) && atScrollEnd(getElem("mainContent"));
}

function showNextPage(repeat) {
    if (!pageQueue) return;
    if (currentSpreadIncludesLastPage()) {
        if (kthoomRenderStats.committedPage !== currentImage) return;
        const content = getElem("mainContent");
        if (!atScrollEnd(content)) {
            content.scrollTop += Math.max(1, Math.floor(content.clientHeight * 0.9));
        } else if (settings.autoClose && !repeat && readerAtEnd()) {
            requestReaderExit();
        }
        return;
    }
    currentImage = getSpreadIndices(currentImage).slice(-1)[0] + 1;
    pageDisplayUpdate();
}

// Check immediate neighbours first. Bisect distant jumps while keeping
// the current page when the viewport edge is in a gutter.
function stripPageAt(top) {
    let low = currentImage, high = currentImage;
    if (low + 1 < totalImages && pageSlots[low + 1].getBoundingClientRect().top <= top) {
        low++;
        high = totalImages - 1;
        if (low === high || pageSlots[low + 1].getBoundingClientRect().top > top) return low;
    } else if (high > 0 && pageSlots[high - 1].getBoundingClientRect().bottom > top) {
        high--;
        low = 0;
        if (!high || pageSlots[high - 1].getBoundingClientRect().bottom <= top) return high;
    } else {
        return currentImage;
    }
    const forward = low > currentImage;
    while (low < high) {
        const mid = Math.floor((low + high) / 2);
        const box = pageSlots[forward ? mid + 1 : mid].getBoundingClientRect();
        if ((forward ? box.top : box.bottom) <= top) low = mid + 1;
        else high = mid;
    }
    return low;
}

function scrollCurrentImageIntoView() {
    const content = getElem("mainContent");
    content.scrollTop = settings.pageDisplay === 1 ?
        pageSlots[currentImage].getBoundingClientRect().top - content.getBoundingClientRect().top + content.scrollTop : 0;
    prevScrollPosition = content.scrollTop;
}

function stepReaderViewport(backward, repeat) {
    const content = getElem("mainContent");
    if (backward ? content.scrollTop > 1 : !atScrollEnd(content)) {
        const step = Math.max(1, Math.floor(content.clientHeight * 0.9));
        content.scrollTop += backward ? -step : step;
    } else if (!repeat) {
        if (backward) showPrevPage();
        else showNextPage();
    }
}

kthoom.syncReaderWheel = (() => {
    // A trackpad gesture can keep sending momentum events after a page commits.
    let lastWheel = -Infinity;
    let distance = 0;
    let consumedDirection = 0;
    let beganAtEnd = false;
    function onWheel(event) {
        if (!pageQueue || window.readerLens?.active() || event.defaultPrevented || event.ctrlKey || event.metaKey ||
            event.shiftKey || event.altKey || window.visualViewport?.scale > 1 ||
            window.readerEnd?.isOpen() || readerTour?.active() || readerToolbar.active() ||
            readerNavigation.active() || readerSpreads.active() || event.currentTarget.closest("[inert]") ||
            document.querySelector("dialog[open]")) return;
        const discrete = event.deltaMode !== WheelEvent.DOM_DELTA_PIXEL;
        const dy = event.deltaY;
        if (!dy || Math.abs(event.deltaX) >= Math.abs(dy)) return;
        const repeat = event.timeStamp - lastWheel < 250;
        if (!repeat) beganAtEnd = readerAtEnd();
        if (!repeat || discrete) {
            distance = 0;
            consumedDirection = 0;
        }
        lastWheel = event.timeStamp;
        const direction = Math.sign(dy);
        const strip = settings.pageDisplay === 1;
        const forward = strip || settings.direction === 0 ? dy > 0 : dy < 0;
        // Keep scrolling the last strip page natively. Only a fresh gesture
        // that starts at its bottom may invoke the configured end action.
        if (strip && forward && currentSpreadIncludesLastPage() && !readerAtEnd()) {
            consumedDirection = direction;
            return;
        }
        event.preventDefault();
        if (consumedDirection === direction) {
            distance = 0;
            return;
        }
        // Line/page ticks are discrete. Pixel deltas need deliberate travel,
        // including when reversing before the previous gesture settles.
        if (Math.sign(distance) !== direction) distance = 0;
        distance += dy;
        if (!discrete && Math.abs(distance) < 40) return;
        consumedDirection = direction;
        distance = 0;
        if (forward && readerAtEnd()) {
            if (!beganAtEnd) return;
            beganAtEnd = false;
        }
        if (!strip) stepReaderViewport(!forward, false);
        else if (forward) showNextPage();
        else showPrevPage();
    }
    // Native strip scrolling should never wait on a non-passive listener.
    let enabled = false;
    return (content) => {
        const next = Number(settings.wheelflip) === 1;
        if (next === enabled) return;
        enabled = next;
        lastWheel = -Infinity;
        // The desktop arrow hit areas overlay the pages but are siblings.
        for (const surface of [content, getElem("left"), getElem("right")]) {
            if (enabled) surface.addEventListener("wheel", onWheel, {passive: false});
            else surface.removeEventListener("wheel", onWheel);
        }
    };
})();

function keyHandler(evt) {
    if (evt.defaultPrevented || evt.isComposing || evt.keyCode === 229 ||
        evt.ctrlKey || evt.altKey || evt.metaKey || window.readerEnd?.isOpen() || window.readerControls?.active()) return;
    if (window.readerLens?.active()) {
        if (evt.key === "Escape") {
            evt.preventDefault();
            window.readerLens.close();
        }
        return;
    }
    if (readerTour?.active() || evt.target.closest?.("#operation-tour")) return;
    if (getElem("settings-modal").classList.contains("md-show")) {
        if (evt.key === "Escape" && !evt.shiftKey && !evt.repeat) {
            evt.preventDefault();
            document.querySelector("#settings-modal .closer").click();
        }
        return;
    }
    if (pageFavorites && pageFavorites.handleKey(evt)) return;
    if (readerSpreads.handleKey(evt)) return;
    if (readerToolbar.handleKey(evt) || readerNavigation.handleKey(evt)) return;
    if (evt.key === "Escape" && !evt.shiftKey) {
        evt.preventDefault();
        if (!evt.repeat) closeReaderWindow();
        return;
    }
    // Let focused controls handle Space and arrow keys natively.
    if (evt.target.closest?.("button, input, select, textarea, [contenteditable]")) return;
    if (evt.keyCode === kthoom.Key.SPACE && evt.target.closest?.("#sidebar, a[href]")) return;
    if (evt.shiftKey && evt.keyCode !== kthoom.Key.SPACE) return;
    switch (evt.keyCode) {
        case kthoom.Key.LEFT:
            evt.preventDefault();
            showLeftPage(evt.repeat);
            break;
        case kthoom.Key.RIGHT:
            evt.preventDefault();
            showRightPage(evt.repeat);
            break;
        case kthoom.Key.S:
            settings.pageDisplay = 0;
            updatePage();
            break;
        case kthoom.Key.O:
            settings.pageDisplay = 1;
            updatePage();
            break;
        case kthoom.Key.L:
            settings.rotateTimes--;
            if (settings.rotateTimes < 0) {
                settings.rotateTimes = 3;
            }
            updatePage();
            break;
        case kthoom.Key.R:
            settings.rotateTimes++;
            if (settings.rotateTimes > 3) {
                settings.rotateTimes = 0;
            }
            updatePage();
            break;
        case kthoom.Key.F:
            if (!settings.hflip && !settings.vflip) {
                settings.hflip = true;
            } else if (settings.hflip === true && settings.vflip === true) {
                settings.vflip = false;
                settings.hflip = false;
            } else if (settings.hflip === true) {
                settings.vflip = true;
                settings.hflip = false;
            } else if (settings.vflip === true) {
                settings.hflip = true;
            }
            updatePage();
            break;
        case kthoom.Key.W:
            settings.fitMode = kthoom.Key.W;
            updatePage();
            break;
        case kthoom.Key.H:
            settings.fitMode = kthoom.Key.H;
            updatePage();
            break;
        case kthoom.Key.B:
            settings.fitMode = kthoom.Key.B;
            updatePage();
            break;
        case kthoom.Key.N:
            settings.fitMode = kthoom.Key.N;
            updatePage();
            break;
        case kthoom.Key.SPACE:
            evt.preventDefault();
            stepReaderViewport(evt.shiftKey, evt.repeat);
            break;
        default:
            //console.log('KeyCode', evt.keyCode);
            break;
    }
}

function requestReaderExit(mode = settings.autoClose) {
    if (!readerAtEnd() || window.readerEnd?.isOpen()) return;
    function proceed() {
        if (mode === 1) closeReaderWindow();
        else window.readerContinuity?.open(mode);
    }
    if (readerProgress) readerProgress.exit(proceed);
    else proceed();
}

async function init(filename) {
    rememberGalleryModal();
    var request = new XMLHttpRequest();
    // TouchSwipe may emit a tap before the same gesture's native click.
    let tapHandled = false;
    let touchStart;
    let cancelled = false;
    // Helper to map a pointer (mouse/touch) location on the canvas to a flip action
    function flipByPointer(event, target) {
        if (window.visualViewport?.scale > 1 || window.readerLens?.active()) return;
        var evt = event || window.event;
        var canvasEl = (target && target.tagName && target.tagName.toLowerCase() === 'canvas')
            ? target
            : ($('.mainImage').eq(currentImage)[0] || (evt.target || target));
        if (!canvasEl) return;
        var rect = canvasEl.getBoundingClientRect ? canvasEl.getBoundingClientRect() : { left: 0, top: 0, width: canvasEl.clientWidth||0, height: canvasEl.clientHeight||0 };
        // WebKit may report (0,0) on touchend itself. TouchSwipe can pass
        // either a native event or jQuery's wrapper.
        const point = evt.originalEvent?.changedTouches?.[0] || evt.changedTouches?.[0] || evt;
        const clientX = point.clientX ?? evt.originalEvent?.clientX ?? evt.pageX;
        const clientY = point.clientY ?? evt.originalEvent?.clientY ?? evt.pageY;
        if (!Number.isFinite(clientX) || !Number.isFinite(clientY)) return;

        // One center zone across the spread, clipped to the visible page
        // when panning a zoomed image. A pending first page has no canvas yet.
        const content = getElem("mainContent");
        const viewport = content.getBoundingClientRect();
        const strip = settings.pageDisplay === 1;
        const vertical = !strip && settings.rotateTimes % 2 === 1;
        const paper = settings.pageDisplay === 2 || !rect.width || !rect.height ? viewport : rect;
        const start = vertical ? Math.max(paper.top, viewport.top) : Math.max(paper.left, viewport.left);
        const end = vertical ? Math.min(paper.bottom, viewport.bottom) : Math.min(paper.right, viewport.right);
        if (end <= start) return;
        const fraction = ((vertical ? clientY : clientX) - start) / (end - start);
        const left = !strip && settings.rotateTimes >= 2 ? fraction > 0.5 : fraction < 0.5;
        const profile = window.readerControls?.profile();
        const lower = clientY > viewport.top + (viewport.height * 0.75);
        const edge = profile === "turn" || (profile === "onehand" && lower) ? 0.43 : 0.35;
        if (fraction >= edge && fraction <= 1 - edge) {
            content.focus({preventScroll: true});
            toggleReaderControls();
        } else if (left) {
            showLeftPage();
        } else {
            showRightPage();
        }
        return true;
    }
    if (calibre.readerPreferences && window.readerContinuity) settings.autoClose = 2;
    kthoom.loadSettings();
    setTheme();
    readerNavigation = createReaderNavigation();
    readerToolbar = createReaderToolbar();
    readerSpreads = createSpreadControls();
    initProgressClick();
    document.body.classList.toggle("webkit", /AppleWebKit/.test(navigator.userAgent));
    document.addEventListener("keydown", keyHandler);
    let resizeTimer;
    function resize() {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(() => {
            resizeTimer = null;
            if (pageQueue) pageQueue.request(false, readingPoint);
        }, 90);
    }
    $(window).on("resize orientationchange", resize);
    // Moving a window between displays need not change its CSS dimensions.
    function watchResolution() {
        if (!window.matchMedia) return;
        const query = window.matchMedia("(resolution: " + (window.devicePixelRatio || 1) + "dppx)");
        function changed() {
            if (query.removeEventListener) query.removeEventListener("change", changed);
            else query.removeListener(changed);
            watchResolution();
            resize();
        }
        if (query.addEventListener) query.addEventListener("change", changed);
        else if (query.addListener) query.addListener(changed);
    }
    watchResolution();
    // A tap on the hidden bar only reveals it, never activates a hidden action.
    getElem("titlebar").addEventListener("click", function(event) {
        if (event.target === this) toggleReaderControls(true);
    });
    document.addEventListener("pointermove", (event) => {
        if (event.pointerType === "mouse" && (event.clientY < 20 || event.clientY > innerHeight - 24 ||
            event.target.closest("#titlebar, #reader-navigation"))) {
            toggleReaderControls(true);
        }
    });
    $("#reader-retry").on("click", function() {
        if (pageQueue) updatePage();
        else window.location.reload();
    });

    // Open TOC menu
    $("#slider").click(function() {
        $("#sidebar").toggleClass("open");
        $("#main").toggleClass("closed");
        const opening = document.getElementById("sidebar").classList.contains("open");
        $(this).attr("aria-expanded", String(opening));
        toggleReaderControls(true);
        if (opening) scrollTocToActive(true);
        document.getElementById(opening ? "tocView" : "mainContent").focus({preventScroll: true});
        if (pageQueue) pageQueue.refreshThumbs();
    });

    // Open Settings modal
    $("#setting").click(function() {
        $("#settings-modal").addClass("md-show");
        getElem("main").inert = true;
        getElem("sidebar").inert = true;
        document.querySelector("#settings-modal .closer").focus({preventScroll: true});
    });

    $("#settings input, #cacheMiB").on("change", function() {
        const value = this.type === "checkbox" ? this.checked : this.value;
        settings[this.name] = /^\d+$/.test(value) ? Number(value) : value;
        if (this.name === "autoClose") {
            kthoom.saveSettings();
            return;
        }
        if (this.name === "prefetch") {
            settings.prefetch = Math.max(0, Math.min(20, Math.round(Number(value) || 0)));
        }
        updatePage();
    });

    // Close modal
    $(".closer, .overlay").click(function() {
        $("#settings-modal").removeClass("md-show");
        getElem("main").inert = false;
        getElem("sidebar").inert = false;
        getElem("mainContent").focus({preventScroll: true});
        toggleReaderControls(true);
    });

    // TOC thumbnail pagination
    $("#thumbnails").off('click.__kthoomThumb').on('click.__kthoomThumb', 'a', function(ev){
        ev.preventDefault();
        var page = $(this).data("page");
        if (typeof page === "number") {
            if (document.documentElement.classList.contains("reader-fullscreen") &&
                getElem("sidebar").classList.contains("open")) {
                getElem("slider").click();
            }
            readerNavigation.jump(page);
        }
    });

    // F11 changes display-mode without necessarily entering DOM fullscreen.
    const host = immersiveReaderHost();
    const fullscreenMode = window.matchMedia && window.matchMedia("(display-mode: fullscreen)");
    const canFullscreen = typeof screenfull !== "undefined" && screenfull && screenfull.isEnabled;
    const fullscreenButton = $("#fullscreen");
    let showTitleInBrowserFullscreen = false;
    function nativeFullscreen() {
        return !!(document.fullscreenElement || document.webkitFullscreenElement);
    }
    function syncFullscreen() {
        const browser = fullscreenMode && fullscreenMode.matches;
        const native = nativeFullscreen();
        if (!browser || native) showTitleInBrowserFullscreen = false;
        if (native || browser) document.body.classList.remove("pseudo-fullscreen");
        const active = host ? host.active() : native || (browser && !showTitleInBrowserFullscreen) ||
            document.body.classList.contains("pseudo-fullscreen");
        const root = document.documentElement.classList;
        const changed = root.contains("reader-fullscreen") !== active;
        root.toggle("reader-fullscreen", active);
        // On exit the canvas still has its full height until the debounced resize.
        // Don't let focus scroll the title out of the clipping container.
        if (changed) getElem("main").scrollTop = 0;
        fullscreenButton.attr("aria-pressed", String(active));
        if (changed && pageQueue) resize();
    }
    function setViewportFullscreen(active) {
        document.body.classList.toggle("pseudo-fullscreen", active);
        syncFullscreen();
        getElem("mainContent").focus({preventScroll: true});
    }
    if (host) window.addEventListener("calibre-immersive-change", syncFullscreen);
    $(document).on("fullscreenchange webkitfullscreenchange", syncFullscreen);
    if (fullscreenMode) {
        if (fullscreenMode.addEventListener) fullscreenMode.addEventListener("change", syncFullscreen);
        else fullscreenMode.addListener(syncFullscreen);
    }
    syncFullscreen();
    fullscreenButton.off("click.__fs").on("click.__fs", function() {
        if (host) {
            host.toggle();
        } else if (!nativeFullscreen() && fullscreenMode && fullscreenMode.matches) {
            // Only the browser can leave F11. Let the reader restore its own controls.
            showTitleInBrowserFullscreen = !showTitleInBrowserFullscreen;
            syncFullscreen();
        } else if (document.body.classList.contains("pseudo-fullscreen")) {
            setViewportFullscreen(false);
        } else if (canFullscreen) {
            screenfull.toggle().catch(function() {
                if (!nativeFullscreen()) setViewportFullscreen(true);
            });
        } else {
            setViewportFullscreen(true);
        }
        getElem("mainContent").focus({preventScroll: true});
    });

    // A rejected automatic request gets one retry on a reading gesture.
    if (!host && Number(settings.autoFullscreen) === 1 && !nativeFullscreen() && !fullscreenMode?.matches) {
        if (!canFullscreen) {
            setViewportFullscreen(true);
        } else {
            const content = getElem("mainContent");
            // Touch has no transient activation until release. Keep the retry
            // available for a real reading gesture, even after a cancelled tap.
            const events = ["pointerup", "click", "touchend"];
            const hasActivation = () => !navigator.userActivation || navigator.userActivation.isActive;
            let cancelled = false;
            function cleanup() {
                cancelled = true;
                events.forEach((type) => content.removeEventListener(type, armOnce, true));
                document.removeEventListener("keydown", armOnce, true);
                fullscreenButton.off("click", cleanup);
                if (fullscreenMode && fullscreenMode.removeEventListener) {
                    fullscreenMode.removeEventListener("change", cleanup);
                }
            }
            async function armOnce(e) {
                if (readerTour?.active()) return;
                if (Number(settings.autoFullscreen) !== 1 || e.key === "Escape" || e.key === "F11" ||
                    nativeFullscreen() || fullscreenMode?.matches) {
                    cleanup();
                    return;
                }
                if (!e.isTrusted || !hasActivation() || e.isPrimary === false || e.button > 0 || e.touches?.length ||
                    e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || e.isComposing) return;
                if (e.type === "keydown" && !["ArrowLeft", "ArrowRight", "PageUp", "PageDown", " "].includes(e.key)) return;
                if (e.target.closest?.("button, a, input, select, textarea, dialog, #sidebar, #titlebar, " +
                    "#reader-navigation, #settings-modal, #reader-pair-toast")) return;
                cleanup();
                try {
                    await screenfull.request(document.documentElement);
                    syncFullscreen();
                    content.focus({preventScroll: true});
                } catch (_) {
                    // The viewport fallback is already active. Do not restore
                    // it if the user explicitly exited while waiting.
                    syncFullscreen();
                }
            }
            function arm() {
                if (cancelled) return;
                setViewportFullscreen(true);
                events.forEach((type) => content.addEventListener(type, armOnce, true));
                document.addEventListener("keydown", armOnce, true);
            }
            fullscreenButton.on("click", cleanup);
            if (fullscreenMode && fullscreenMode.addEventListener) {
                fullscreenMode.addEventListener("change", cleanup);
            }
            if (!hasActivation()) {
                arm();
            } else {
                try {
                    screenfull.request(document.documentElement).then(cleanup, arm);
                } catch (_) {
                    arm();
                }
            }
        }
    }

    // Keep modified clicks available for opening the gallery separately.
    (function(){
        var $close = $("#closeTab");
        $close.off('click.__close').on('click.__close', function(e){
            if (e.ctrlKey || e.shiftKey || e.altKey || e.metaKey || e.button > 0) return;
            e.preventDefault();
            closeReaderWindow();
        });
    })();

    // Focus the scrollable area so that keyboard scrolling work as expected
    $("#mainContent").focus();


    const surface = getElem("mainContent");
    window.readerLens = createReaderLens(surface, () => {
        cancelled = true;
    }, () =>
        !pageQueue || pageQueue.pendingJump() || readerTour?.active() || readerNavigation.active() ||
        readerToolbar.active() || readerSpreads.active() ||
        getElem("settings-modal").classList.contains("md-show") || window.readerEnd?.isOpen());
    surface.addEventListener("touchstart", (event) => {
        const point = event.touches[0];
        touchStart = {x: point.clientX, y: point.clientY, time: event.timeStamp};
        cancelled = event.touches.length !== 1 || window.readerLens.active();
    }, {passive: true});
    surface.addEventListener("touchmove", (event) => {
        const point = event.touches[0];
        if (touchStart && Math.hypot(point.clientX - touchStart.x, point.clientY - touchStart.y) > 12) {
            tapHandled = true;
        }
    }, {passive: true});
    surface.addEventListener("touchcancel", () => { cancelled = true; }, {passive: true});
    surface.addEventListener("touchend", (event) => {
        if (touchStart && event.timeStamp - touchStart.time >= 500) tapHandled = true;
    }, {passive: true});
    function turn(swipe) {
        tapHandled = true;
        if (!cancelled && !(window.visualViewport?.scale > 1)) swipe();
    }
    $("#mainContent").on("pointerdown touchstart", function(event) {
        if (event.type === "pointerdown") cancelled = event.originalEvent.isPrimary === false || window.readerLens.active();
        tapHandled = false;
    }).swipe({
        swipeRight: function() { turn(showLeftPage); },
        swipeLeft: function() { turn(showRightPage); },
        tap: function(e, target) {
            if (cancelled || tapHandled) return;
            // Handle taps on touch devices where click may be suppressed
            tapHandled = !!flipByPointer(e, target);
        },
        // Avoid blocking taps/clicks from bubbling when not handled
        allowPageScroll: "auto"
    });

    $("#mainContent").on("click", function(e) {
        if (cancelled || tapHandled) {
            tapHandled = false;
            return;
        }
        flipByPointer(e, e.target);
    });

    $("#mainContent").on("scroll", function() {
        // Resize can clamp offsets before the replacement canvas is ready.
        if (!pageQueue || resizeTimer || pageQueue.pendingJump()) return;
        const delta = this.scrollTop - prevScrollPosition;
        if (!delta && this.scrollLeft === readerLeft) return;
        readerLeft = this.scrollLeft;
        prevScrollPosition = this.scrollTop;
        if (settings.pageDisplay !== 1 || !this.classList.contains("long-strip")) {
            if (currentImage === savedPage) rememberReadingPoint(this);
            return;
        }
        const top = this.getBoundingClientRect().top + 1;
        // A short last page cannot scroll all the way up to the viewport's top.
        const index = atScrollEnd(this) ? totalImages - 1 : stripPageAt(top);
        if (index !== currentImage) {
            currentImage = index;
            pageQueue.request(true);
        } else if (currentImage === savedPage) {
            rememberReadingPoint(this);
        }
    });

    if (typeof ZipStream !== "undefined" && /^(cbz|zip)$/i.test(calibre.archiveType)) {
        try {
            const streamed = await ZipStream.open(filename);
            if (streamed && streamed.entries.length) {
                // Some engines expose only zlib-wrapped deflate. ZIP uses raw deflate.
                // A rejected format must fall back before the streaming queue starts.
                if (streamed.requiresDecompressionStream) new DecompressionStream("deflate-raw");
                const collator = new Intl.Collator("en", {numeric: true, sensitivity: "base"});
                const ordered = streamed.entries.sort((a, b) => collator.compare(a.name, b.name));
                window.ComicPrefetch?.attach(ordered, calibre);
                openPages(ordered);
                return;
            }
        } catch (err) {
            // Non-streamable archives continue through the full download path.
        }
    }
    request.open("GET", filename);
    request.responseType = "arraybuffer";
    request.onprogress = function(event) {
        if (event.lengthComputable) updateProgress(Math.round(event.loaded / event.total * 100), "Downloading…");
    };
    request.onload = function() {
        if (request.status >= 200 && request.status < 300) loadFromArrayBuffer(request.response);
        else openPages([]);
    };
    request.onerror = () => openPages([]);
    request.send();
}

// Watch installed canvases, never the prefetch queue, strip placeholders or thumbnails.
window.trackReaderActivity = function(config) {
    const account = config.readerPreferences?.account;
    const revision = config.progressRevision;
    const visit = config.readerVisit;
    if ((!config.activityUrl && !config.progressBase) || !account || !revision || !visit ||
        !window.IntersectionObserver) return;

    const content = getElem("mainContent");
    const minimumMs = 500;
    const idleMs = 45000;
    // The URL also includes the edition UUID. A reused numeric book ID must
    // never inherit a removed book's pending activity.
    const prefix = ["reader-activity", account, config.activityUrl, revision, ""].join(":");
    const visible = new Map();
    const pending = new Map();
    const batches = [];
    let sequence = 0;
    const inFlight = new Set();
    let paused = document.hidden;
    let idleAt = 0;
    // Anchor device clocks to the server visit. Some mobile clocks stop during sleep.
    const start = Math.floor(visit / 1000);
    const response = performance.getEntriesByType("navigation")[0]?.responseStart || 0;
    const offset = start - response;
    const wallOffset = offset + performance.now() - Date.now();
    let slept = 0;
    const now = () => Math.floor(offset + performance.now() + slept);
    const mode = () => content.classList.contains("long-strip") ? "strip" :
        content.classList.contains("two-pages") ? "double" : "single";

    function remove(key) {
        pending.delete(key);
        try {
            sessionStorage.removeItem(key);
        } catch { /* Storage unavailable. */ }
    }

    // Each packet owns its storage key so a late acknowledgement after navigation
    // cannot erase a newer visit. Never persist the CSRF token.
    function restore() {
        try {
            for (const key of Object.keys(sessionStorage)) {
                if (!key.startsWith(prefix)) continue;
                const item = JSON.parse(sessionStorage.getItem(key));
                if (item && key === prefix + item.visit + ":" + item.sequence) pending.set(key, item);
            }
        } catch { /* Live delivery still works without storage. */ }
    }

    async function send() {
        if (navigator.onLine === false || (!paused && inFlight.size)) return;
        // Navigation can freeze JS before an older ACK arrives. Start the
        // newest keepalive immediately and never post the same packet twice.
        const queue = paused ? Array.from(pending).reverse() : pending;
        for (const [key, item] of queue) {
            if (inFlight.has(key) || !pending.has(key)) continue;
            inFlight.add(key);
            try {
                const body = new URLSearchParams({...item, account, revision});
                const csrf = document.querySelector("input[name=csrf_token]");
                body.set("csrf_token", csrf.value);
                const post = () => fetch(config.activityUrl,
                    {method: "POST", body, priority: "low", keepalive: true, redirect: "error"});
                let result = await post();
                // Flask-WTF rejects expired tokens before payload validation (422).
                // Retry once with the same identity. Keep the batch on another 400.
                if (result.status === 400) {
                    const fresh = await fetch(config.activityUrl, {headers: {"X-Reader-Account": String(account)},
                        priority: "low", cache: "no-store", redirect: "error"});
                    if (!fresh.ok) break;
                    const {token} = await fresh.json();
                    if (!token) break;
                    csrf.value = token;
                    body.set("csrf_token", token);
                    result = await post();
                }
                if (result.status !== 201 && ![403, 404, 409, 410, 412, 422].includes(result.status)) break;
                remove(key);
            } catch {
                // Retry the same visit and sequence on reconnect.
                break;
            } finally {
                inFlight.delete(key);
            }
        }
    }

    function record(canvas, time, reading) {
        if (!config.activityUrl) return;
        const end = Math.min(time, idleAt);
        // A delayed batch timer can exceed the server's two-minute segment limit.
        while (end - reading.from > 120000) record(canvas, reading.from + 120000, reading);
        if (end - reading.from < minimumMs || reading.sent === end) return;
        let batch = batches[batches.length - 1];
        if (!batch || batch.mode !== reading.mode || batch.segments.length === 100) {
            batch = {mode: reading.mode, segments: [], partial: []};
            batches.push(batch);
        }
        const segments = batch.segments;
        const last = segments[segments.length - 1];
        const page = Number(canvas.dataset.page) + 1;
        if (last && last[0] === reading.from && last[1] === end && last[2].length < 32) {
            last[2].push(page);
        } else {
            segments.push([reading.from, end, [page]]);
        }
        if (page === totalImages && !reading.reachedEnd) batch.partial.push(segments.length - 1);
        // Server unions intervals. Keep the shortest valid overlap for short tails.
        reading.from = end - minimumMs;
        reading.sent = end;
    }

    function flush() {
        const time = now();
        visible.forEach((reading, canvas) => record(canvas, time, reading));
        for (const batch of batches) {
            const item = {visit, sequence: ++sequence, device: window.calibreDeviceType || "desktop",
                total: totalImages, mode: batch.mode, segments: JSON.stringify(batch.segments)};
            if (batch.partial.length) item.partial_ends = JSON.stringify(batch.partial);
            const key = prefix + visit + ":" + sequence;
            pending.set(key, item);
            while (pending.size > 128) remove(pending.keys().next().value);
            try {
                sessionStorage.setItem(key, JSON.stringify(item));
            } catch { /* Retry in memory. */ }
        }
        batches.length = 0;
        send();
    }

    function active() {
        if (paused) return;
        const time = now();
        if (time >= idleAt) {
            visible.forEach((reading, canvas) => {
                record(canvas, time, reading);
                reading.from = time;
            });
        }
        idleAt = time + idleMs;
    }

    function leave(canvas) {
        const reading = visible.get(canvas);
        if (reading) record(canvas, now(), reading);
        visible.delete(canvas);
    }

    function reachedEnd() {
        const last = visible.get(pageSlots[totalImages - 1]);
        if (last && !last.reachedEnd && readerAtEnd()) last.reachedEnd = true;
    }
    if (config.activityUrl) {
        config.reachedEnd = reachedEnd;
        content.addEventListener?.("scroll", reachedEnd, {passive: true});
    }

    // A strip often exposes the next page. Require half of the shorter of
    // page and viewport, so a tall page still qualifies at a small canvas ratio.
    const observer = new IntersectionObserver((entries) => {
        const layout = mode();
        const minimum = layout === "strip" ? 0.5 : 0.2;
        for (const entry of entries) {
            const canvas = entry.target;
            const height = Math.min(entry.boundingClientRect.height, entry.rootBounds?.height || window.innerHeight);
            if (!paused && canvas.isConnected && canvas.width > 1 && entry.intersectionRatio > 0 &&
                height > 0 && entry.intersectionRect.height >= height * minimum) {
                if (!visible.has(canvas)) {
                    active();
                    const reading = {from: now(), mode: layout};
                    visible.set(canvas, reading);
                    if (Number(canvas.dataset.page) + 1 === totalImages && window.readerProgress) reachedEnd();
                    // Share the visibility and dwell gates without enabling analytics for opt-outs.
                    if (window.readerProgress) setTimeout(() => {
                        if (!paused && !document.hidden && canvas.isConnected && canvas.width > 1 &&
                            visible.get(canvas) === reading) {
                            window.readerProgress.observe(Number(canvas.dataset.page) + 1);
                        }
                    }, minimumMs);
                }
            } else {
                leave(canvas);
            }
        }
    }, {threshold: [0, 0.0001, 0.0005, 0.001, 0.002, 0.005,
        ...Array.from({length: 50}, (_, i) => (i + 1) / 100)]});

    function watch(canvas) {
        if (!paused && canvas.isConnected && canvas.width > 1 && canvas.dataset?.page) {
            observer.observe(canvas);
        }
    }

    new MutationObserver((changes) => {
        if (paused) return;
        for (const change of changes) {
            if (change.type === "attributes") {
                const canvas = change.target;
                if (canvas.width <= 1) {
                    observer.unobserve(canvas);
                    leave(canvas);
                } else {
                    watch(canvas);
                }
                continue;
            }
            for (const canvas of change.removedNodes) {
                if (canvas.nodeType === 1) observer.unobserve(canvas);
                leave(canvas);
            }
            change.addedNodes.forEach(watch);
        }
    }).observe(content, {childList: true, subtree: true, attributes: true, attributeFilter: ["width"]});

    // A layout change can reuse the same visible canvas without crossing any threshold.
    new MutationObserver(() => {
        const layout = mode();
        visible.forEach((reading, canvas) => {
            if (reading.mode === layout) return;
            leave(canvas);
            observer.unobserve(canvas);
            watch(canvas);
        });
    }).observe(content, {attributes: true, attributeFilter: ["class"]});

    function pause() {
        if (paused) return;
        paused = true;
        flush();
        visible.clear();
        observer.disconnect();
    }

    function resume() {
        if (!paused || document.hidden || window.readerEnd?.isOpen()) return;
        paused = false;
        slept += Math.max(0, Date.now() + wallOffset - now());
        content.querySelectorAll("canvas[data-page]").forEach(watch);
        send();
    }

    document.addEventListener("visibilitychange", () => document.hidden ? pause() : resume());
    window.addEventListener("pagehide", pause);
    window.addEventListener("pageshow", resume);
    config.endPanelActivity = (open) => open ? pause() : resume();
    if (!config.activityUrl) return;
    restore();
    if (!paused && pending.size) send();
    for (const event of ["pointerdown", "keydown", "wheel", "touchstart"]) {
        document.addEventListener(event, active, {passive: true});
    }
    window.addEventListener("online", send);
    window.setInterval(flush, 30000);
};
