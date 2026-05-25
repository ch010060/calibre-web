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
/* global screenfull, bitjs, Uint8Array, opera, loadArchiveFormats, archiveOpenFile */
/* exported init, event */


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
var unarchiver = null;
var currentImage = 0;
var imageFiles = [];
var imageFilenames = [];
var totalImages = 0;
var prevScrollPosition = 0;
// Keep reference to archive entries for on-demand re-decompression
var archiveEntries = null;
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
    autoClose: 0, // 0 = Disable auto close, 1 = Enable auto close
    autoFullscreen: 0, // 0 = Disabled, 1 = Enabled (attempt fullscreen on open)
    pageDisplay: 0, // 0 = Single Page, 1 = Long Strip, 2 = Two Pages
    prefetch: 5, // number of pages to prefetch ahead
    upscaleMode: 'best', // 'best' | 'ai' (legacy crisp/smooth/sharpened map to best)
    dipMode: 'disabled' // 'disabled' | 'autocontrast' | 'autolevels'
};

var KTHOOM_CANVAS_EDGE_LIMIT = 8192;
var KTHOOM_CANVAS_PIXEL_LIMIT = 16777216; // ~16MP
var kthoomCanvasLimits = null;

var kthoomRenderStats = {
    objectUrlsCreated: 0,
    objectUrlsRevoked: 0,
    imageBitmapsOpened: 0,
    imageBitmapsClosed: 0,
    prefetchPrepared: 0,
    prefetchUsed: 0,
    prefetchStale: 0,
    prefetchEvicted: 0,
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

function computeEffectiveDpr(targetW, targetH) {
    var desiredDpr = Math.min(window.devicePixelRatio || 1, 2.0);
    var limits = getSafeCanvasLimits();
    var maxByEdge = Math.min(limits.edge / Math.max(1, targetW), limits.edge / Math.max(1, targetH));
    var maxByPixels = Math.sqrt(limits.pixels / Math.max(1, targetW * targetH));
    var effectiveDpr = Math.max(1, Math.min(desiredDpr, maxByEdge, maxByPixels));
    if (!isFinite(effectiveDpr) || effectiveDpr <= 0) effectiveDpr = 1;
    return {
        desired: desiredDpr,
        effective: effectiveDpr,
        clamped: effectiveDpr + 0.0001 < desiredDpr,
        limits: limits
    };
}

function clampCanvasCssTarget(targetW, targetH) {
    var limits = getSafeCanvasLimits();
    var factor = Math.min(
        limits.edge / Math.max(1, targetW),
        limits.edge / Math.max(1, targetH),
        Math.sqrt(limits.pixels / Math.max(1, targetW * targetH))
    );
    if (!isFinite(factor)) factor = 1;
    if (factor >= 1) {
        return {width: targetW, height: targetH, factor: 1, clamped: false};
    }
    return {
        width: Math.max(1, Math.floor(targetW * factor)),
        height: Math.max(1, Math.floor(targetH * factor)),
        factor: factor,
        clamped: true
    };
}

function applyCanvasBackingSize(canvas, targetW, targetH, dprInfo, metadata, timing) {
    var dpr = dprInfo.effective;
    var backingW = Math.max(1, Math.floor(targetW * dpr));
    var backingH = Math.max(1, Math.floor(targetH * dpr));
    var allocStart = performance.now();
    var reusedBacking = canvas.width === backingW && canvas.height === backingH;
    if (!reusedBacking) {
        canvas.width = backingW;
        canvas.height = backingH;
    }
    if (canvas.style.width !== targetW + "px") canvas.style.width = targetW + "px";
    if (canvas.style.height !== targetH + "px") canvas.style.height = targetH + "px";
    if (timing) timing.allocationMs = performance.now() - allocStart;
    canvas.__kthoomRender = $.extend({}, metadata || {}, {
        targetW: targetW,
        targetH: targetH,
        backingW: backingW,
        backingH: backingH,
        desiredDpr: dprInfo.desired,
        effectiveDpr: dpr,
        effectiveDprClamped: dprInfo.clamped,
        canvasLimitEdge: dprInfo.limits.edge,
        canvasLimitPixels: dprInfo.limits.pixels,
        reusedBacking: reusedBacking,
        renderedAt: Date.now()
    });
    return canvas.__kthoomRender;
}

function recordRenderSample(sample) {
    kthoomRenderStats.lastRender = sample;
    kthoomRenderStats.renderSamples.push(sample);
    if (kthoomRenderStats.renderSamples.length > 300) {
        kthoomRenderStats.renderSamples.splice(0, kthoomRenderStats.renderSamples.length - 300);
    }
}

function markPrefetchPrepared(canvas, pageIndex) {
    var ahead = parseInt(settings.prefetch, 10);
    if (isNaN(ahead) || ahead < 0) ahead = 5;
    if (!canvas || pageIndex < 0 || pageIndex === currentImage) return;
    if (pageIndex < currentImage || pageIndex > currentImage + ahead) return;
    canvas.__kthoomPrefetchPreparedFor = currentImage + ":" + pageIndex;
    canvas.__kthoomPrefetchUsedFor = null;
    kthoomRenderStats.prefetchPrepared++;
}

function markPrefetchUsed(canvas) {
    if (!canvas || !canvas.__kthoomPrefetchPreparedFor) return;
    if (canvas.__kthoomPrefetchUsedFor === canvas.__kthoomPrefetchPreparedFor) return;
    canvas.__kthoomPrefetchUsedFor = canvas.__kthoomPrefetchPreparedFor;
    kthoomRenderStats.prefetchUsed++;
}

function evictCanvasBacking(canvas) {
    if (!canvas || canvas.__kthoomBackingEvicted) return;
    if (canvas.offsetWidth > 0 && canvas.offsetHeight > 0) return;
    if (!canvas.__kthoomRender && canvas.width <= 1 && canvas.height <= 1) return;
    canvas.__kthoomBackingEvicted = true;
    canvas.width = 1;
    canvas.height = 1;
    canvas.__kthoomRender = null;
    kthoomRenderStats.prefetchEvicted++;
}

function evictHiddenCanvasBackings() {
    var ahead = parseInt(settings.prefetch, 10);
    if (isNaN(ahead) || ahead < 0) ahead = 5;
    $(".mainImage").each(function(index) {
        if (!$(this).hasClass("hide")) return;
        if (index >= currentImage && index <= currentImage + ahead) return;
        evictCanvasBacking(this);
    });
}

function closeImageBitmap(bitmap) {
    if (bitmap && typeof bitmap.close === 'function') {
        try {
            bitmap.close();
            kthoomRenderStats.imageBitmapsClosed++;
        } catch (_) {}
    }
}

kthoom.saveSettings = function() {
    settings.upscaleMode = normalizeUpscaleMode(settings.upscaleMode);
    localStorage.kthoomSettings = JSON.stringify(settings);
};

kthoom.loadSettings = function() {
    try {
        if (!localStorage.kthoomSettings) {
            return;
        }

        $.extend(settings, JSON.parse(localStorage.kthoomSettings));
        settings.upscaleMode = normalizeUpscaleMode(settings.upscaleMode);

        kthoom.setSettings();
    } catch (err) {
        alert("Error load settings");
    }
};

kthoom.setSettings = function() {
    normalizeUpscaleControls();
    settings.upscaleMode = normalizeUpscaleMode(settings.upscaleMode);
    // Set settings control values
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
    $("#progress").off('click.__kthoom').on('click.__kthoom', function(e) {
        try {
            var clientX = e.clientX || (e.originalEvent && e.originalEvent.clientX) || e.pageX;
            if (clientX == null) return;
            // Ignore clicks that fall under left/right controls or title area
            var ignore = false;
            ['#opener', '#title-controls', '#metainfo', '#book-title'].forEach(function(sel){
                var el = document.querySelector(sel);
                if (!el) return;
                var r = el.getBoundingClientRect();
                if (clientX >= r.left && clientX <= r.right) ignore = true;
            });
            if (ignore) return; // do not seek when tapping near controls/title

            var offset = $(this).offset();
            var x = e.pageX - offset.left;
            var rate = settings.direction === 0 ? x / $(this).width() : 1 - x / $(this).width();
            currentImage = Math.max(1, Math.ceil(rate * totalImages)) - 1;
            updatePage();
        } catch(err) { console.warn('progress click ignored:', err); }
    });
}

function loadFromArrayBuffer(ab) {
    const collator = new Intl.Collator('en', { numeric: true, sensitivity: 'base' });
    // Load only needed archive formats to avoid unnecessary asm.js/runtime warnings
    var ext = (window.calibre && (window.calibre.archiveType||'').toLowerCase()) || '';
    var map = { 'cbz': 'zip', 'cbr': 'rar', 'cbt': 'tar', 'zip':'zip','rar':'rar','tar':'tar' };
    var needed = map[ext] ? [map[ext]] : ['rar','zip','tar'];
    // Fallback via server endpoint for CBR if client-side RAR fails
    function tryServerComicFallback() {
        try {
            if (!window.calibre || !window.calibre.bookId) return false;
            var fmt = (window.calibre.archiveType||'').toLowerCase();
            if (fmt !== 'cbr' && fmt !== 'rar') return false;

            // Probe page 0 to learn total page count
            var urlBase = '/ajax/getcomic/' + encodeURIComponent(window.calibre.bookId) + '/' + encodeURIComponent(fmt) + '/';
            $.get(urlBase + '0')
                .done(function(resp){
                    try {
                        var data = (typeof resp === 'string') ? JSON.parse(resp) : resp;
                        if (!data || typeof data.last !== 'number') { console.warn('Server fallback: invalid response'); return; }

                        totalImages = (data.last|0) + 1;
                        imageFiles = new Array(totalImages);
                        imageFilenames = new Array(totalImages);
                        thumbnailReady = new Array(totalImages);

                        // Pre-populate thumbnails placeholders
                        var $thumbs = $("#thumbnails");
                        $thumbs.empty();
                        for (let i = 0; i < totalImages; i++) {
                            $thumbs.append("<li><a data-page='"+(i+1)+"'><img src='' alt='thumb'/><span>"+(i+1)+"</span></a></li>");
                        }
                        // Pre-create canvases
                        for (let i = 0; i < totalImages; i++) drawCanvas(i);

                        // Loader queue
                        let loading = false;
                        const loadQueue = [];
                        const inQueue = new Set();
                        function processQueue() {
                            if (loading) return;
                            const index = loadQueue.shift();
                            if (typeof index === 'undefined') return;
                            inQueue.delete(index);
                            loading = true;
                            $.get(urlBase + String(index))
                                .done(function(r){
                                    try {
                                        var d = (typeof r === 'string') ? JSON.parse(r) : r;
                                        if (!d || !d.content) throw new Error('empty');
                                        var imgFile = { filename: d.name, dataURI: d.content };
                                        imageFiles[index] = imgFile;
                                        imageFilenames[index] = d.name;
                                        setImage(imgFile.dataURI, $(".mainImage")[index], function(){
                                            try {
                                                var mainCanvas = $(".mainImage")[index];
                                                if (mainCanvas) {
                                                    var tw = 160;
                                                    var th = Math.max(1, Math.round(mainCanvas.height * (tw / Math.max(1, mainCanvas.width))));
                                                    var tcanvas = document.createElement('canvas');
                                                    tcanvas.width = tw; tcanvas.height = th;
                                                    var tx = tcanvas.getContext('2d');
                                                    try { tx.imageSmoothingEnabled = true; tx.imageSmoothingQuality = 'high'; } catch(_) {}
                                                    tx.drawImage(mainCanvas, 0, 0, tw, th);
                                                    var thumbURL = tcanvas.toDataURL('image/jpeg', 0.7);
                                                    var $thumbImg = $("#thumbnails a[data-page='" + (index + 1) + "'] img");
                                                    if ($thumbImg.length) $thumbImg.attr('src', thumbURL);
                                                    thumbnailReady[index] = true;
                                                }
                                            } catch(_) {}
                                        });
                                        if (index === 0 && currentImage === 0) updatePage();
                                    } catch(e) { console.warn('Server fallback decode failed', e); setImage('error', $(".mainImage")[index]); }
                                })
                                .fail(function(){ setImage('error', $(".mainImage")[index]); })
                                .always(function(){ loading = false; setTimeout(processQueue, 0); });
                        }
                        function enqueue(i, priority) {
                            if (i < 0 || i >= totalImages) return;
                            if (imageFiles[i]) return;
                            if (inQueue.has(i)) return;
                            if (priority) loadQueue.unshift(i); else loadQueue.push(i);
                            inQueue.add(i);
                            processQueue();
                        }
                        // Kickoff
                        if (currentImage < 0) currentImage = 0;
                        if (currentImage >= totalImages) currentImage = totalImages - 1;
                        enqueue(currentImage, true);
                        var prefetch = parseInt(settings.prefetch, 10); if (isNaN(prefetch) || prefetch < 0) prefetch = 5;
                        for (let k = 1; k <= prefetch; k++) enqueue(currentImage + k, false);

                        // Hook updatePage to prioritize current page
                        const originalUpdatePage = updatePage;
                        updatePage = function() { originalUpdatePage(); enqueue(currentImage, true); for (let k = 1; k <= prefetch; k++) enqueue(currentImage + k, false); };

                        // UI hooks
                        $("#thumbnails").off('click.__kthoomThumb').on('click.__kthoomThumb', 'a', function(ev){ ev.preventDefault(); var p = $(this).data('page'); if (typeof p === 'number') { currentImage = p - 1; updatePage(); } });

                        // Done
                        updateProgress(100);
                        updatePage();
                    } catch(err) {
                        console.warn('Server fallback init failed', err);
                    }
                })
                .fail(function(){ console.warn('Server fallback unavailable'); });
            return true;
        } catch(e) { console.warn('Server fallback error', e); }
        return false;
    }
    loadArchiveFormats(needed, function() {
        // Open the file as an archive
        archiveOpenFile(ab, function (archive) {
            if (!archive) {
                // If RAR failed, try server-backed fallback
                if (map[ext] === 'rar') {
                    tryServerComicFallback();
                }
                return;
            }

            console.info('Uncompressing ' + archive.archive_type + ' ...');
            const entries = archive.entries.sort((a,b) => collator.compare(a.name, b.name));
            archiveEntries = entries;
            totalImages = entries.length;

            // Prepare arrays sized to total pages
            imageFiles = new Array(totalImages);
            imageFilenames = new Array(totalImages);
            thumbnailReady = new Array(totalImages);

            // Pre-populate the TOC thumbnails with placeholders for all pages
            try {
                var $thumbs = $("#thumbnails");
                $thumbs.empty();
                for (let i = 0; i < totalImages; i++) {
                    $thumbs.append(
                        "<li>"+
                        "<a data-page='"+(i+1)+"'>"+
                        "<img src='' alt='thumb'/>"+
                        "<span>"+(i+1)+"</span>"+
                        "</a>"+
                        "</li>"
                    );
                }
            } catch(popErr) { console.warn('Populate thumbnails failed', popErr); }

            // Pre-create canvases for all pages so layout is immediate
            for (let i = 0; i < totalImages; i++) {
                drawCanvas(i);
            }

            // Sequential, lazy loader with prefetch window (adaptive)
            let loading = false;
            let loadedCount = 0;
            const loadQueue = [];
            const inQueue = new Set();
            var adaptivePrefetch = null; // null means use setting
            function getPrefetchAhead() {
                var maxn = parseInt(settings.prefetch, 10);
                if (isNaN(maxn) || maxn < 0) maxn = 5;
                if (adaptivePrefetch == null) return maxn;
                return Math.max(0, Math.min(maxn, adaptivePrefetch|0));
            }

            function processQueue() {
                if (loading) return;
                const index = loadQueue.shift();
                if (typeof index === 'undefined') return;
                inQueue.delete(index);
                loading = true;

                const e = entries[index];
                // Ensure target canvas exists
                if (!$(".mainImage")[index]) {
                    drawCanvas(index);
                }
                e.readData(function(d) {
                    try {
                        const data = { filename: e.name, fileData: d };
                        const imgFile = new kthoom.ImageFile(data);

                        imageFiles[index] = imgFile;
                        imageFilenames[index] = e.name;
                        setImage(imgFile, $(".mainImage")[index], function() {
                            // After rendering, generate a lightweight thumbnail and release full-size bytes
                            try {
                                var mainCanvas = $(".mainImage")[index];
                                if (mainCanvas) {
                                    var tw = 160; // thumbnail width
                                    var th = Math.max(1, Math.round(mainCanvas.height * (tw / Math.max(1, mainCanvas.width))));
                                    var tcanvas = document.createElement('canvas');
                                    tcanvas.width = tw;
                                    tcanvas.height = th;
                                    var tx = tcanvas.getContext('2d');
                                    try { tx.imageSmoothingEnabled = true; tx.imageSmoothingQuality = 'high'; } catch(_) {}
                                    tx.drawImage(mainCanvas, 0, 0, tw, th);
                                    var thumbURL = tcanvas.toDataURL('image/jpeg', 0.7);
                                    var $thumbImg = $("#thumbnails a[data-page='" + (index + 1) + "'] img");
                                    if ($thumbImg.length) $thumbImg.attr('src', thumbURL);
                                    thumbnailReady[index] = true;
                                }
                            } catch(thumbErr) { console.warn('Thumbnail generation failed', thumbErr); }

                            releaseImageFileData(imgFile);
                        });

                        // Thumbnails list is pre-populated; just update this page's image when ready

                        loadedCount++;
                        updateProgress(Math.round(loadedCount / totalImages * 100), 'Decoding…');

                        // Show first page as soon as it's ready
                        if (index === 0 && currentImage === 0) {
                            updatePage();
                        }
                    } catch (err) {
                        console.error('Failed to decode image #' + (index + 1), err);
                        setImage('error', $(".mainImage")[index]);
                    } finally {
                        loading = false;
                        setTimeout(processQueue, 0);
                    }
                });
            }

            function enqueue(index, priority) {
                if (index < 0 || index >= totalImages) return;
                if (imageFiles[index]) return; // already loaded
                if (inQueue.has(index)) return;
                if (priority) {
                    loadQueue.unshift(index);
                } else {
                    loadQueue.push(index);
                }
                inQueue.add(index);
                processQueue();
            }

            // Start from bookmarked/current page and prefetch next pages
            if (currentImage < 0) currentImage = 0;
            if (currentImage >= totalImages) currentImage = totalImages - 1;
            enqueue(currentImage, true);
            for (let k = 1, m = getPrefetchAhead(); k <= m; k++) enqueue(currentImage + k, false);

            // On page updates, prioritize current and next page
            const originalUpdatePage = updatePage;
            updatePage = function() {
                originalUpdatePage();
                enqueue(currentImage, true);
                for (let k = 1, m = getPrefetchAhead(); k <= m; k++) enqueue(currentImage + k, false);
            };

            // Ensure UI reflects the bookmarked/current page and start loading it
            updatePage();
        });
    });
}

function scrollTocToActive() {
    try {
        $(".page").text((currentImage + 1) + "/" + totalImages);

        var $toc = $("#tocView");
        // Mark the current page in the TOC
        $("#tocView a[data-page]").removeClass("active");
        var $link = $("#tocView a[data-page='" + (currentImage + 1) + "']");
        if ($link.length) {
            $link.addClass("active");
            // Align the active item to the top of the visible area to avoid mis-centering during dynamic image loads
            var li = $link.closest('li')[0];
            if (li && $toc.length) {
                var targetTop = li.offsetTop; // relative to the scroll container
                $toc.stop().animate({ scrollTop: Math.max(0, targetTop) }, 180);
            }
        }
    } catch(err) { /* ignore */ }
}

function updatePage() {
    if(currentImage + 1 == totalImages){
        // Mark as read at last page
        setRead();
    }

    scrollTocToActive();
    scrollCurrentImageIntoView();
    updateProgress();
    pageDisplayUpdate();
    setTheme();

    if(settings.arrow){
        $("#left").show();
        $("#right").show();
    }
    else{
        $("#left").hide();
        $("#right").hide();
    }

    kthoom.setSettings();
    kthoom.saveSettings();

    setBookmark();
}

function setTheme() {
    $("body").toggleClass("dark-theme", settings.theme === "dark");
	$("#mainContent").toggleClass("disabled-scrollbar", settings.scrollbar === 0);
}

function pageDisplayUpdate() {
    var $content = $("#mainContent");
    $content.removeClass("two-pages long-strip");
    $(".mainImage").addClass("hide");
    function showPageCanvas(index) {
        var canvas = $(".mainImage").eq(index).removeClass("hide")[0];
        if (canvas && canvas.__kthoomBackingEvicted) {
            reloadImageAt(index);
        }
        markPrefetchUsed(canvas);
    }
    if (settings.pageDisplay === 0) {
        showPageCanvas(currentImage);
    } else if (settings.pageDisplay === 1) {
        $(".mainImage").removeClass("hide").each(function() { markPrefetchUsed(this); });
        $content.addClass("long-strip");
        scrollCurrentImageIntoView();
    } else if (settings.pageDisplay === 2) {
        $content.addClass("two-pages");
        var pages = getSpreadIndices(currentImage);
        pages.forEach(function(p){ if (p >=0 && p < totalImages) showPageCanvas(p); });
        // apply gutter
        var gutter = parseInt(settings.twoPagesGutter, 10) || 0;
        try { $content.css('gap', gutter + 'px'); } catch(_){ }
    }
    evictHiddenCanvasBackings();
}

function getSpreadIndices(idx) {
    if (settings.pageDisplay !== 2) return [idx];
    // Alignment based on reading direction: 0=L2R (Western) => start right; 1=R2L (Manga) => start left
    var start = (settings.direction === 0) ? 'right' : 'left';
    if (start === 'right' && idx === 0) return [0];
    var base;
    if (start === 'left') {
        base = idx - (idx % 2);
    } else {
        base = idx - 1;
        if (base < 0) base = 0;
    }
    var pair = [base];
    if (base + 1 < totalImages) pair.push(base + 1);
    return pair;
}

function isSingleSpreadAt(idx) {
    return getSpreadIndices(idx).length === 1;
}

function currentSpreadIncludesLastPage() {
    if (totalImages <= 0) return false;
    if (settings.pageDisplay !== 2) return currentImage >= totalImages - 1;
    return getSpreadIndices(currentImage).indexOf(totalImages - 1) !== -1;
}

function closeReaderWindow() {
    try { if (typeof setBookmark === 'function') setBookmark(); } catch(_) {}
    try { window.close(); } catch(_) {}
    try {
        if (window.history && window.history.length > 1) {
            window.history.back();
            return;
        }
    } catch(_) {}
    try {
        if (document.referrer) {
            window.location.href = document.referrer;
            return;
        }
    } catch(_) {}
    try { window.location.href = '/'; } catch(_) {}
}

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
    $("#progress .bar-read").css({ width: totalImages === 0 ? 0 : Math.round((currentImage + 1) / totalImages * 100) + "%"});
}

function setImage(url, _canvas, onRendered) {
    // Prefer provided canvas; otherwise try current page; finally last canvas
    var canvas = _canvas || $(".mainImage")[currentImage] || $(".mainImage").slice(-1)[0];
    var x = canvas.getContext('2d', { willReadFrequently: true }) || canvas.getContext('2d');

    $("#mainText").hide();
    if (url === "error") {
        x.fillStyle = "black";
        x.textAlign = "center";
        x.font = "24px sans-serif";
        x.strokeStyle = (settings.theme === "dark") ? "white" : "black";
        x.fillText("Unable to decompress image #" + (currentImage + 1), innerWidth / 2, 100);

        $(".mainImage").slice(-1).addClass("error");
    } else {
        if ($("body").css("scrollHeight") / innerHeight > 1) {
            $("body").css("overflowY", "scroll");
        }

        var imageFile = (url && typeof url === "object") ? url : null;
        var sourceUrl = imageFile ? imageFile.dataURI : url;
        var decodeStartedAt = performance.now();
        canvas.__kthoomRenderGeneration = (canvas.__kthoomRenderGeneration || 0) + 1;
        var renderGeneration = canvas.__kthoomRenderGeneration;

        function renderLoadError() {
            var dprErr = Math.min(window.devicePixelRatio || 1, 2.0);
            canvas.width = Math.max(1, Math.floor((innerWidth - 100) * dprErr));
            canvas.height = Math.max(1, Math.floor(300 * dprErr));
            if (typeof x.setTransform === 'function') {
                x.setTransform(dprErr, 0, 0, dprErr, 0, 0);
            } else {
                x.scale(dprErr, dprErr);
            }
            x.fillStyle = "black";
            x.font = "50px sans-serif";
            x.strokeStyle = "black";
            var failedImage = imageFiles[currentImage] || imageFile || {};
            x.fillText("Page #" + (currentImage + 1) + " (" +
                (failedImage.filename || "unknown") + ")", innerWidth / 2, 100);
            x.fillStyle = "black";
            x.fillText("Is corrupt or not an image", innerWidth / 2, 200);

            var xhr = new XMLHttpRequest();
            if (sourceUrl && /(html|htm)$/.test(failedImage.filename || "")) {
                xhr.open("GET", sourceUrl, true);
                xhr.onload = function() {
                    $("#mainText").css("display", "");
                    $("#mainText").innerHTML("<iframe style=\"width:100%;height:700px;border:0\" src=\"data:text/html," + escape(xhr.responseText) + "\"></iframe>");
                };
                xhr.send(null);
            } else if (sourceUrl && !/(jpg|jpeg|png|gif|webp|avif)$/.test(failedImage.filename || "") && failedImage.data && failedImage.data.uncompressedSize < 10 * 1024) {
                xhr.open("GET", sourceUrl, true);
                xhr.onload = function() {
                    $("#mainText").css("display", "");
                    $("#mainText").innerText(xhr.responseText);
                };
                xhr.send(null);
            }
        }

        function renderDecodedImage(img, cleanupImage) {
            if (canvas.__kthoomRenderGeneration !== renderGeneration) {
                kthoomRenderStats.prefetchStale++;
                if (typeof cleanupImage === 'function') {
                    try { cleanupImage(); } catch(cleanupErr) { console.warn('image cleanup failed', cleanupErr); }
                }
                return;
            }
            var renderStartedAt = performance.now();
            var timing = {
                decodeMs: Math.max(0, renderStartedAt - decodeStartedAt),
                allocationMs: 0,
                drawMs: 0,
                postProcessMs: 0,
                cleanupMs: 0,
                layoutMs: 0
            };
            var imgW = img.width,
                imgH = img.height;

            // Normalize rotation
            settings.rotateTimes = (4 + settings.rotateTimes) % 4;

            // Natural rotated dimensions
            var natW = (settings.rotateTimes % 2 === 1) ? imgH : imgW;
            var natH = (settings.rotateTimes % 2 === 1) ? imgW : imgH;

            // Container and constraints
            var $content = $("#mainContent");
            var containerW = $content.width() || innerWidth;
            if ($content.hasClass('two-pages')) {
                var visible = $content.find('.mainImage:not(.hide)').length;
                if (visible >= 2) {
                    containerW = Math.max(1, Math.floor(containerW / 2));
                }
                try { $content.css('gap', '0px'); } catch(_g) {}
            }
            var containerH = innerHeight - 50;

            // Compute target scale based on fit mode
            var scale = 1;
            switch (settings.fitMode) {
                case kthoom.Key.W: // fit width
                    scale = containerW / natW; break;
                case kthoom.Key.H: // fit height
                    scale = containerH / natH; break;
                case kthoom.Key.B: // best (fit both)
                    scale = Math.min(containerW / natW, containerH / natH); break;
                case kthoom.Key.N: // native: avoid upscaling, but clamp to container to prevent huge canvases
                default:
                    scale = Math.min(1, Math.min(containerW / natW, containerH / natH));
                    break;
            }
            if (!isFinite(scale) || scale <= 0) scale = 1;

            // Target display size
            var targetW = Math.max(1, Math.floor(natW * scale));
            var targetH = Math.max(1, Math.floor(natH * scale));
            var cssClamp = clampCanvasCssTarget(targetW, targetH);
            targetW = cssClamp.width;
            targetH = cssClamp.height;

            var dprInfo = computeEffectiveDpr(targetW, targetH);
            var pageIndex = $(".mainImage").index(canvas);
            var renderMetadata = applyCanvasBackingSize(canvas, targetW, targetH, dprInfo, {
                naturalW: imgW,
                naturalH: imgH,
                rotatedNaturalW: natW,
                rotatedNaturalH: natH,
                fitMode: settings.fitMode,
                pageDisplay: settings.pageDisplay,
                rotateTimes: settings.rotateTimes,
                hflip: !!settings.hflip,
                vflip: !!settings.vflip,
                pageIndex: pageIndex,
                cssClampFactor: cssClamp.factor,
                cssTargetClamped: cssClamp.clamped
            }, timing);
            canvas.__kthoomBackingEvicted = false;

            x.save();
            // Map drawing units to CSS pixels
            if (typeof x.setTransform === 'function') {
                x.setTransform(dprInfo.effective, 0, 0, dprInfo.effective, 0, 0);
            } else {
                x.scale(dprInfo.effective, dprInfo.effective);
            }
            // Let the "best" path use browser high-quality resampling, then add light sharpen only for upscales.

            // Center at display size, rotate, flip, then scale image to display size
            x.translate(targetW / 2, targetH / 2);
            x.rotate(Math.PI / 2 * settings.rotateTimes);
            if (settings.vflip) x.scale(1, -1);
            if (settings.hflip) x.scale(-1, 1);

            // Uniform scale to map natural rotated size to target size
            var dispScale = Math.min(targetW / natW, targetH / natH);
            if (!isFinite(dispScale) || dispScale <= 0) dispScale = 1;
            var isUpscale = dispScale > 1.0001;
            var mode = normalizeUpscaleMode(settings.upscaleMode);
            settings.upscaleMode = mode;
            x.imageSmoothingEnabled = true;
            try { x.imageSmoothingQuality = 'high'; } catch(_) {}
            try { canvas.style.imageRendering = 'auto'; } catch(_) {}
            x.scale(dispScale, dispScale);

            // Draw centered
            var drawStart = performance.now();
            x.drawImage(img, -imgW / 2, -imgH / 2, imgW, imgH);
            timing.drawMs = performance.now() - drawStart;

            x.restore();

            var cleanupStart = performance.now();
            if (typeof cleanupImage === 'function') {
                try { cleanupImage(); } catch(cleanupErr) { console.warn('image cleanup failed', cleanupErr); }
            }
            timing.cleanupMs = performance.now() - cleanupStart;

            // Optional DIP for pale scans
            var postStart = performance.now();
            if (settings.dipMode === 'autocontrast') {
                try { applyAutoContrast(canvas); } catch(e) { console.warn('contrast failed', e); }
            } else if (settings.dipMode === 'autolevels') {
                try { applyAutoLevels(canvas); } catch(e) { console.warn('autolevels failed', e); }
            }
            if (isUpscale && mode === 'best') {
                try { applyLightSharpen(canvas); } catch(e) { console.warn('sharpen failed', e); }
            }
            timing.postProcessMs = performance.now() - postStart;

            var layoutStart = performance.now();
            canvas.style.display = "";
            $("body").css("overflowY", "");
            timing.layoutMs = performance.now() - layoutStart;
            timing.totalMs = performance.now() - renderStartedAt;
            renderMetadata.dispScale = dispScale;
            renderMetadata.upscaleMode = mode;
            renderMetadata.isUpscale = isUpscale;
            renderMetadata.timing = timing;
            recordRenderSample(renderMetadata);
            markPrefetchPrepared(canvas, pageIndex);
            if (typeof onRendered === 'function') {
                try { onRendered(); } catch(e) { console.error(e); }
            }

            // AI Upscale: request server SR image sized to current target and swap in when ready
            try {
                if (mode === 'ai' && dispScale > 1.0001 && window.calibre && window.calibre.bookId) {
                    var pageIdx = pageIndex;
                    if (pageIdx >= 0) {
                        var bookId = window.calibre.bookId;
                        var srUrl = '/api/sr/' + encodeURIComponent(bookId) + '?page=' + pageIdx + '&tw=' + targetW + '&th=' + targetH;
                        if (!canvas._srApplied || canvas._srApplied !== srUrl) {
                            canvas._srApplied = srUrl;
                            setTimeout(function(){
                                try {
                                    if (canvas._srApplied === srUrl && canvas.__kthoomRenderGeneration === renderGeneration) {
                                        setImage(srUrl, canvas);
                                    } else {
                                        kthoomRenderStats.prefetchStale++;
                                    }
                                } catch(_){}
                            }, 0);
                        }
                    }
                } else {
                    canvas._srApplied = null;
                }
            } catch(_e) {}
        }

        function loadViaObjectURL() {
            try {
                sourceUrl = imageFile ? ensureImageFileURL(imageFile) : sourceUrl;
            } catch (e) {
                console.warn('Object URL fallback failed', e);
                renderLoadError();
                return;
            }
            if (!sourceUrl) {
                renderLoadError();
                return;
            }
            var img = new Image();
            img.onerror = renderLoadError;
            img.onload = function() {
                renderDecodedImage(img);
            };
            img.src = sourceUrl;
        }

        if (imageFile && imageFile.blob && canUseImageBitmap(imageFile.mimeType)) {
            decodeStartedAt = performance.now();
            createImageBitmap(imageFile.blob).then(function(bitmap) {
                kthoomRenderStats.imageBitmapsOpened++;
                try {
                    renderDecodedImage(bitmap, function() {
                        closeImageBitmap(bitmap);
                    });
                } catch (renderErr) {
                    closeImageBitmap(bitmap);
                    throw renderErr;
                }
            }).catch(function(err) {
                console.warn('ImageBitmap decode failed, falling back to object URL', err);
                loadViaObjectURL();
            });
        } else {
            loadViaObjectURL();
        }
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

function renderThumbnailFromImageFile(imageFile, pageIndex, done) {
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
            setThumbnailFromDecodedImage(pageIndex, img);
            finish();
        };
        img.onerror = finish;
        img.src = src;
    }

    if (imageFile && imageFile.blob && canUseImageBitmap(imageFile.mimeType)) {
        createImageBitmap(imageFile.blob).then(function(bitmap) {
            kthoomRenderStats.imageBitmapsOpened++;
            try {
                setThumbnailFromDecodedImage(pageIndex, bitmap, function() {
                    closeImageBitmap(bitmap);
                });
                finish();
            } catch (thumbErr) {
                closeImageBitmap(bitmap);
                throw thumbErr;
            }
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
            var r=0,g=0,b=0,a=0;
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
        var r=d[i], g=d[i+1], b=d[i+2];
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

function reloadImageAt(index) {
    if (!imageFiles[index]) return;
    if (imageFiles[index].dataURI || imageFiles[index].blob) {
        setImage(imageFiles[index], $(".mainImage")[index]);
    } else if (archiveEntries && archiveEntries[index]) {
        archiveEntries[index].readData(function(d){
            try {
                var tmp = new kthoom.ImageFile({ filename: imageFilenames[index], fileData: d });
                imageFiles[index] = tmp;
                setImage(tmp, $(".mainImage")[index], function(){ releaseImageFileData(tmp); });
            } catch(e) { console.error('Failed to reload image', e); }
        });
    }
}

// reloadImages is a slow process when multiple images are involved. Only used when sizing/render settings changed.
function reloadImages() {
    for (var i = 0; i < imageFiles.length; i++) {
        reloadImageAt(i);
    }
}

function showLeftPage() {
    if (settings.direction === 0) {
        showPrevPage();
    } else {
        showNextPage();
    }
}

function showRightPage() {
    if (settings.direction === 0) {
        showNextPage();
    } else {
        showPrevPage();
    }
}

function showPrevPage() {
    if (settings.pageDisplay === 2) {
        // two-pages: jump by spread size (1 if single, else 2)
        var step = isSingleSpreadAt(currentImage) ? 1 : 2;
        // alignment special case: if at index 0 and start is 'right', can't go back
        if (!(settings.twoPagesStart === 'right' && currentImage === 0)) {
            currentImage = Math.max(0, currentImage - step);
        }
    } else {
        currentImage--;
    }
    if (currentImage < 0) {
        // Freeze on the current page.
        currentImage++;
    } else {
        updatePage();
    }
}

function showNextPage() {
    if (currentSpreadIncludesLastPage()) {
        if (settings.autoClose) {
            closeReaderWindow();
        }
        return;
    }
    if (settings.pageDisplay === 2) {
        var step = isSingleSpreadAt(currentImage) ? 1 : 2;
        currentImage = Math.min(totalImages - 1, currentImage + step);
    } else {
        currentImage++;
    }
    if (currentImage >= totalImages) {
        // Freeze on the current page.
        currentImage--;
        // Close window at the end of the book
        if(settings.autoClose){
            closeReaderWindow();
        }
    } else {
        updatePage();
    }
}

function scrollCurrentImageIntoView() {
    if(settings.pageDisplay == 0) {
        // This will scroll all the way up when Single Page is selected
		$("#mainContent").scrollTop(0);
    } else {
        // This will scroll to the image when Long Strip is selected
        $("#mainContent").stop().animate({
            scrollTop: $(".mainImage").eq(currentImage).offset().top + $("#mainContent").scrollTop() - $("#mainContent").offset().top
        }, 200);
    }
}

function updateScale() {
    var canvasArray = $("#mainContent > canvas");
    var maxheight = innerHeight - 50;

    canvasArray.css("width", "");
    canvasArray.css("height", "");
    canvasArray.css("maxWidth", "");
    canvasArray.css("maxHeight", "");

    if(settings.pageDisplay === 0) {
        canvasArray.addClass("hide");
        pageDisplayUpdate();
    }

    switch (settings.fitMode) {
        case kthoom.Key.B:
            canvasArray.css("maxWidth", "100%");
            canvasArray.css("maxHeight", maxheight + "px");
            break;
        case kthoom.Key.H:
            canvasArray.css("maxHeight", maxheight + "px");
            break;
        case kthoom.Key.W:
            canvasArray.css("width", "100%");
            break;
        default:
            break;
    }

    $("#mainContent > canvas.error").css("width", innerWidth - 100);
    $("#mainContent > canvas.error").css("height", 200);

    $("#mainContent").css({maxHeight: maxheight + 5});
    kthoom.setSettings();
    kthoom.saveSettings();
}

function keyHandler(evt) {
    var hasModifier = evt.ctrlKey || evt.shiftKey || evt.metaKey;
    switch (evt.keyCode) {
        case kthoom.Key.LEFT:
            if (hasModifier) break;
            showLeftPage();
            break;
        case kthoom.Key.RIGHT:
            if (hasModifier) break;
            showRightPage();
            break;
        case kthoom.Key.S:
            if (hasModifier) break;
            settings.pageDisplay = 0;
            pageDisplayUpdate();
            reloadImages();
            kthoom.setSettings();
            kthoom.saveSettings();
            break;
        case kthoom.Key.O:
            if (hasModifier) break;
            settings.pageDisplay = 1;
            pageDisplayUpdate();
            reloadImages();
            kthoom.setSettings();
            kthoom.saveSettings();
            break;
        case kthoom.Key.L:
            if (hasModifier) break;
            settings.rotateTimes--;
            if (settings.rotateTimes < 0) {
                settings.rotateTimes = 3;
            }
            updatePage();
			reloadImages();
            break;
        case kthoom.Key.R:
            if (hasModifier) break;
            settings.rotateTimes++;
            if (settings.rotateTimes > 3) {
                settings.rotateTimes = 0;
            }
            updatePage();
			reloadImages();
            break;
        case kthoom.Key.F:
            if (hasModifier) break;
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
			reloadImages();
            break;
        case kthoom.Key.W:
            if (hasModifier) break;
            settings.fitMode = kthoom.Key.W;
            updateScale();
            reloadImages();
            break;
        case kthoom.Key.H:
            if (hasModifier) break;
            settings.fitMode = kthoom.Key.H;
            updateScale();
            reloadImages();
            break;
        case kthoom.Key.B:
            if (hasModifier) break;
            settings.fitMode = kthoom.Key.B;
            updateScale();
            reloadImages();
            break;
        case kthoom.Key.N:
            if (hasModifier) break;
            settings.fitMode = kthoom.Key.N;
            updateScale();
            reloadImages();
            break;
        case kthoom.Key.SPACE:
            if (evt.shiftKey) {
                evt.preventDefault();
                // If it's Shift + Space and the container is at the top of the page
                showPrevPage();
            } else {
                evt.preventDefault();
                // If you're at the bottom of the page and you only pressed space
                showNextPage();
            }
            break;
        default:
            //console.log('KeyCode', evt.keyCode);
            break;
    }
}

function drawCanvas(index) {
    var maxheight = innerHeight - 50;
    var canvasElement = $("<canvas></canvas>");
    var x = canvasElement[0].getContext('2d', { willReadFrequently: true }) || canvasElement[0].getContext('2d');
    canvasElement.addClass("mainImage");

    switch (settings.fitMode) {
        case kthoom.Key.B:
            canvasElement.css("maxWidth", "100%");
            canvasElement.css("maxHeight", maxheight + "px");
            break;
        case kthoom.Key.H:
            canvasElement.css("maxHeight", maxheight + "px");
            break;
        case kthoom.Key.W:
            canvasElement.css("width", "100%");
            break;
        default:
            break;
    }

    if(settings.pageDisplay === 0) {
        canvasElement.addClass("hide");
    }

    // Placeholder text. setImage will override this
    var dpr = Math.min(window.devicePixelRatio || 1, 2.0);
    canvasElement.width = Math.max(1, Math.floor((innerWidth - 100) * dpr));
    canvasElement.height = Math.max(1, Math.floor(200 * dpr));
    if (typeof x.setTransform === 'function') {
        x.setTransform(dpr, 0, 0, dpr, 0, 0);
    } else {
        x.scale(dpr, dpr);
    }
    x.fillStyle = "black";
    x.textAlign = "center";
    x.font = "24px sans-serif";
    x.strokeStyle = (settings.theme === "dark") ? "white" : "black";
    var pageNum = (typeof index === 'number') ? (index + 1) : (currentImage + 1);
    x.fillText("Loading Page #" + pageNum, innerWidth / 2, 100);

    $("#mainContent").append(canvasElement);
}

function setRead() {
      // get csrf_token
      let csrf_token = $("input[name='csrf_token']").val();
      //This sends a read status update to calibreweb.
      $.ajax(calibre.togglereadUrl, {
        method: "post",
        data: {
          csrf_token: csrf_token,
          read_status: true
        }
      }).fail(function (xhr, status, error) {
        console.error(error);
      });
}

async function init(filename) {
    var request = new XMLHttpRequest();
    // Debounce to avoid double-trigger from tap+click on touch devices
    var lastFlipAt = 0;
    // Helper to map a pointer (mouse/touch) location on the canvas to a flip action
    function flipByPointer(event, target) {
        var now = Date.now ? Date.now() : (new Date()).getTime();
        if (now - lastFlipAt < 200) return; // ignore rapid duplicate events
        var evt = event || window.event;
        var canvasEl = (target && target.tagName && target.tagName.toLowerCase() === 'canvas')
            ? target
            : ($('.mainImage').eq(currentImage)[0] || (evt.target || target));
        if (!canvasEl) return;
        var rect = canvasEl.getBoundingClientRect ? canvasEl.getBoundingClientRect() : { left: 0, top: 0, width: canvasEl.clientWidth||0, height: canvasEl.clientHeight||0 };
        var comicWidth = rect.width || canvasEl.clientWidth || 0;
        var comicHeight = rect.height || canvasEl.clientHeight || 0;
        var clientX = (typeof evt.clientX === 'number') ? evt.clientX : (evt.originalEvent && evt.originalEvent.clientX);
        var clientY = (typeof evt.clientY === 'number') ? evt.clientY : (evt.originalEvent && evt.originalEvent.clientY);
        if ((clientX == null || clientY == null) && evt.originalEvent && evt.originalEvent.changedTouches && evt.originalEvent.changedTouches[0]) {
            clientX = evt.originalEvent.changedTouches[0].clientX;
            clientY = evt.originalEvent.changedTouches[0].clientY;
        }
        if (clientX == null && typeof evt.pageX === 'number') clientX = evt.pageX;
        if (clientY == null && typeof evt.pageY === 'number') clientY = evt.pageY;
        if (clientX == null || clientY == null) return;
        var clickX = clientX - (rect.left || 0);
        var clickY = clientY - (rect.top || 0);
        if (isFinite(comicWidth) && comicWidth > 0) {
            if (clickX < 0) clickX = 0; else if (clickX > comicWidth) clickX = comicWidth;
        }
        if (isFinite(comicHeight) && comicHeight > 0) {
            if (clickY < 0) clickY = 0; else if (clickY > comicHeight) clickY = comicHeight;
        }
        var clickedLeft = false;
        switch (settings.rotateTimes) {
            case 0:
                if (settings.pageDisplay === 0) { clickedLeft = clickX < (comicWidth / 2); }
                else { clickedLeft = clickY < (comicHeight / 2); }
                break;
            case 1:
                if (settings.pageDisplay === 0) { clickedLeft = clickY < (comicHeight / 2); }
                else { clickedLeft = clickX > (comicWidth / 2); }
                break;
            case 2:
                if (settings.pageDisplay === 0) { clickedLeft = clickX > (comicWidth / 2); }
                else { clickedLeft = clickY > (comicHeight / 2); }
                break;
            case 3:
                if (settings.pageDisplay === 0) { clickedLeft = clickY > (comicHeight / 2); }
                else { clickedLeft = clickX < (comicWidth / 2); }
                break;
        }
        if (settings.pageDisplay === 0) {
            if (clickedLeft) { showLeftPage(); } else { showRightPage(); }
        } else {
            if (clickedLeft) { showPrevPage(); } else { showNextPage(); }
        }
        lastFlipAt = now;
    }
    // Try streaming open first. Stored AVIF entries do not require browser-side inflate.
    try {
        if (typeof ZipStream !== 'undefined') {
            // Wire network progress into load bar before decoding starts
            let netFetched = 0;
            var adaptivePrefetch = null;
            ZipStream.onProgress(function(delta, total) {
                try {
                    netFetched += (typeof delta === 'number' ? delta : 0);
                    if (total > 0) {
                        const pct = Math.min(99, Math.round((netFetched / total) * 100));
                        updateProgress(pct, 'Streaming…');
                        // crude bandwidth-based adaptive prefetch: bytes/sec over last tick
                        // here we just use average so far
                        var secs = (performance.now() - startTimeMs) / 1000;
                        if (secs > 0.5) {
                            var bps = netFetched / secs;
                            // map bandwidth to prefetch window (capped by user setting later)
                            // <1 Mbps -> 1, <5 Mbps -> 2, <20 Mbps -> 3, else 5
                            var mbps = bps / (1024*1024);
                            if (mbps < 1) adaptivePrefetch = 1;
                            else if (mbps < 5) adaptivePrefetch = 2;
                            else if (mbps < 20) adaptivePrefetch = 3;
                            else adaptivePrefetch = 5;
                        }
                    }
                } catch(_) {}
            });
            const startTimeMs = performance.now();
            const streamed = await ZipStream.open(filename);
            if (streamed && streamed.requiresDecompressionStream && typeof DecompressionStream === 'undefined') {
                console.warn('Streaming archive has compressed entries but DecompressionStream is unavailable; falling back.');
            } else if (streamed && streamed.entries && streamed.entries.length) {
                // Initialize settings and UI first
                kthoom.loadSettings();
                setTheme();
                updateScale();
                initProgressClick();
                document.body.className += /AppleWebKit/.test(navigator.userAgent) ? " webkit" : "";

                // Start with streaming entries (reuse existing pipeline)
                const collator = new Intl.Collator('en', { numeric: true, sensitivity: 'base' });
                const entries = streamed.entries.sort((a,b) => collator.compare(a.name, b.name));
                archiveEntries = entries;
                totalImages = entries.length;

                // Prepare arrays
                imageFiles = new Array(totalImages);
                imageFilenames = new Array(totalImages);
                thumbnailReady = new Array(totalImages);
                // Pre-populate thumbnails list for all pages so TOC always shows full range
                try {
                    var $thumbs = $("#thumbnails");
                    $thumbs.empty();
                    for (let i = 0; i < totalImages; i++) {
                        $thumbs.append(
                            "<li>"+
                            "<a data-page='"+(i+1)+"'>"+
                            "<img src='' alt='thumb'/>"+
                            "<span>"+(i+1)+"</span>"+
                            "</a>"+
                            "</li>"
                        );
                    }
                } catch(popErr) { console.warn('Populate thumbnails failed', popErr); }
                for (let i = 0; i < totalImages; i++) drawCanvas(i);

                let allThumbnailsReady = false;

                // Use same queueing logic as full-download path
                (function setupQueue() {
                    let loading = false;
                    let loadedCount = 0;
                    const loadQueue = [];
                    const inQueue = new Set();
                    function getPrefetchAhead() {
                        var n = parseInt(settings.prefetch, 10);
                        if (isNaN(n) || n < 0) return 5;
                        if (adaptivePrefetch != null) return Math.max(0, Math.min(n, adaptivePrefetch|0));
                        return n;
                    }
                    function processQueue() {
                        if (loading) return;
                        const index = loadQueue.shift();
                        if (typeof index === 'undefined') return;
                        inQueue.delete(index);
                        loading = true;
                        const e = entries[index];
                        if (!$(".mainImage")[index]) drawCanvas(index);
                        e.readData(function(d) {
                            try {
                                const data = { filename: e.name, fileData: d };
                                const imgFile = new kthoom.ImageFile(data);
                                imageFiles[index] = imgFile;
                                imageFilenames[index] = e.name;
                                setImage(imgFile, $(".mainImage")[index], function() {
                                    try {
                                        var mainCanvas = $(".mainImage")[index];
                                        if (mainCanvas) {
                                            var tw = 160;
                                            var th = Math.max(1, Math.round(mainCanvas.height * (tw / Math.max(1, mainCanvas.width))));
                                            var tcanvas = document.createElement('canvas');
                                            tcanvas.width = tw; tcanvas.height = th;
                                            var tx = tcanvas.getContext('2d');
                                            tx.drawImage(mainCanvas, 0, 0, tw, th);
                                            var thumbURL = tcanvas.toDataURL('image/jpeg', 0.7);
                                            var $thumbImg = $("#thumbnails a[data-page='" + (index + 1) + "'] img");
                                            if ($thumbImg.length) $thumbImg.attr('src', thumbURL);
                                            thumbnailReady[index] = true;
                                        }
                                    } catch(thumbErr) { console.warn('Thumbnail generation failed', thumbErr); }
                                    releaseImageFileData(imgFile);
	                                });
	                                // Thumbnails already pre-populated; no need to insert placeholders here
	                                loadedCount++;
	                                if (!allThumbnailsReady) {
	                                    updateProgress(Math.round(loadedCount / totalImages * 100), 'Decoding…');
	                                }
	                                if (index === 0 && currentImage === 0) updatePage();
                            } catch (err) {
                                console.error('Failed to decode image #' + (index + 1), err);
                                setImage('error', $(".mainImage")[index]);
                            } finally {
                                loading = false;
                                setTimeout(processQueue, 0);
                            }
                        });
                    }
                    function enqueue(index, priority) {
                        if (index < 0 || index >= totalImages) return;
                        if (imageFiles[index]) return;
                        if (inQueue.has(index)) return;
                        if (priority) loadQueue.unshift(index); else loadQueue.push(index);
                        inQueue.add(index);
                        processQueue();
                    }
                    if (currentImage < 0) currentImage = 0;
                    if (currentImage >= totalImages) currentImage = totalImages - 1;
                    enqueue(currentImage, true);
                    for (let k = 1, m = getPrefetchAhead(); k <= m; k++) enqueue(currentImage + k, false);
                    const originalUpdatePage = updatePage;
                    updatePage = function() {
                        originalUpdatePage();
                        enqueue(currentImage, true);
                        for (let k = 1, m = getPrefetchAhead(); k <= m; k++) enqueue(currentImage + k, false);
                    };
                    updatePage();
                })();

                // Generate ALL thumbnails eagerly (sequential to limit memory)
                try {
	                    (function generateAllThumbs(i){
	                        if (!entries || i >= entries.length) {
	                            allThumbnailsReady = true;
	                            updateProgress(100);
	                            return;
	                        }
	                        if (thumbnailReady[i]) { setTimeout(function(){ generateAllThumbs(i+1); }, 0); return; }
	                        entries[i].readData(function(d){
	                            try {
	                                var tmp = new kthoom.ImageFile({ filename: entries[i].name, fileData: d });
	                                renderThumbnailFromImageFile(tmp, i, function(){
	                                    setTimeout(function(){ generateAllThumbs(i+1); }, 0);
	                                });
	                            } catch(_) { setTimeout(function(){ generateAllThumbs(i+1); }, 0); }
	                        });
                    })(0);
                } catch(_) {}

                // Hook events and handlers as usual
                $(document).keydown(keyHandler);
                $(window).resize(function() { updateScale(); reloadImages(); });
                $("#slider").click(function() {
                    $("#sidebar").toggleClass("open");
                    $("#main").toggleClass("closed");
                    $(this).toggleClass("icon-menu icon-right");
                    setTimeout(function() {
                        $("#main:not(.closed) #mainContent, #sidebar.open #tocView").focus();
                        // Scroll active TOC item after the drawer finishes animating
                        scrollTocToActive();
                        setTimeout(scrollTocToActive, 200);
                    }, 500);
                });
                $("#setting").click(function() { $("#settings-modal").toggleClass("md-show"); });
                $("#settings input").on("change", function() {
                    var value = this.type === "checkbox" ? this.checked : this.value;
                    value = /^\d+$/.test(value) ? parseInt(value) : value;
                    settings[this.name] = value;
                    if(["hflip", "vflip", "rotateTimes"].includes(this.name)) {
                        reloadImages();
                    } else if(this.name === "direction") {
                        return updateProgress();
                    }
                    updatePage();
                    updateScale();
                });
                $(".closer, .overlay").click(function() { $(".md-show").removeClass("md-show"); $("#mainContent").focus(); });
                $("#mainContent").focus();
                $("#mainContent").swipe({
                    swipeRight: function(){ showLeftPage(); },
                    swipeLeft: function(){ showRightPage(); },
                    tap: function(e, target){ flipByPointer(e, target); },
                    allowPageScroll: "auto"
                });
                $("#mainContent").on('click', function(e){ flipByPointer(e, e.target); });
                // TOC thumbnail pagination (streaming path)
                $("#thumbnails").off('click.__kthoomThumb').on('click.__kthoomThumb', 'a', function(ev){
                    ev.preventDefault();
                    var page = $(this).data("page");
                    if (typeof page === 'number') { currentImage = page - 1; updatePage(); }
                });
                // Fullscreen mode (streaming path, fallback-aware)
                (function(){
                    var $button = $("#fullscreen");
                    var canFullscreen = (typeof screenfull !== "undefined" && screenfull && screenfull.isEnabled);
                    $button.off('click.__fs').on('click.__fs', function() {
                        if (canFullscreen) {
                            screenfull.toggle();
                        } else {
                            $('body').toggleClass('pseudo-fullscreen');
                            var active = $('body').hasClass('pseudo-fullscreen');
                            $button.toggleClass('icon-resize-small', active).toggleClass('icon-resize-full', !active);
                        }
                        $("#mainContent").focus();
                    });
                    if (canFullscreen && screenfull.raw) {
                        document.addEventListener(screenfull.raw.fullscreenchange, function() {
                            screenfull.isFullscreen
                                ? $button.addClass("icon-resize-small").removeClass("icon-resize-full")
                                : $button.addClass("icon-resize-full").removeClass("icon-resize-small");
                        });
                    }
                })();
                // Auto fullscreen if enabled: try immediately, else on first reader interaction; fallback to pseudo-fullscreen
                (function(){
                    try {
                        var enabled = (parseInt(settings.autoFullscreen, 10) === 1) || (settings.autoFullscreen === true);
                        if (!enabled) return;
                        var $button = $("#fullscreen");
                        var canFullscreen = (typeof screenfull !== "undefined" && screenfull && screenfull.isEnabled);

                        function pseudo(){
                            $('body').addClass('pseudo-fullscreen');
                            $button.addClass('icon-resize-small').removeClass('icon-resize-full');
                            $("#mainContent").focus();
                        }
                        function cleanup(){
                            var els = [document.getElementById('mainContent'), document.getElementById('main'), window];
                            ['pointerdown','click','touchstart'].forEach(function(ev){
                                els.forEach(function(el){ if (el) el.removeEventListener(ev, armOnce, true); });
                            });
                            document.removeEventListener('keydown', armOnce, true);
                        }
                        function armOnce(e){
                            // Ignore clicks on chrome controls (settings, menu, fullscreen button, close)
                            var ig = ['setting','slider','fullscreen','closeTab'];
                            if (e && e.target) {
                                for (var i = 0; i < ig.length; i++) {
                                    var el = document.getElementById(ig[i]);
                                    if (el && (el === e.target || (el.contains && el.contains(e.target)))) return; // ignore
                                }
                                var tb = document.getElementById('titlebar');
                                if (tb && (tb === e.target || (tb.contains && tb.contains(e.target)))) return; // ignore header
                            }
                            cleanup(); requestNow();
                        }
                        function arm(){
                            var els = [document.getElementById('mainContent'), document.getElementById('main')];
                            ['pointerdown','click','touchstart'].forEach(function(ev){
                                els.forEach(function(el){ if (el) el.addEventListener(ev, armOnce, true); });
                            });
                            document.addEventListener('keydown', armOnce, true);
                        }
                        function requestNow(){
                            if (canFullscreen) {
                                try {
                                    var p = screenfull.request(document.documentElement);
                                    if (p && typeof p.then === 'function') {
                                        p.then(function(){ cleanup(); $("#mainContent").focus(); }).catch(function(){ /* ignore */ });
                                    }
                                } catch(_) {}
                            } else {
                                pseudo();
                            }
                        }
                        if (canFullscreen) {
                            var done = false;
                            try {
                                var attempt = screenfull.request(document.documentElement);
                                if (attempt && typeof attempt.then === 'function') {
                                    attempt.then(function(){ done = true; cleanup(); }).catch(function(){ arm(); });
                                } else {
                                    // No promise support; arm interaction just in case
                                    arm();
                                }
                            } catch(e) {
                                arm();
                            }
                            // If request didn’t immediately succeed, keep the gesture arm active
                        } else {
                            // No Fullscreen API: fallback immediately
                            pseudo();
                        }
                    } catch(_) {}
                })();
                // Close tab / navigate back (streaming path)
                (function(){
                    var $close = $("#closeTab");
                    $close.off('click.__close').on('click.__close', function(e){
                        e.preventDefault();
                        closeReaderWindow();
                    });
                })();
                return; // streamed path handled, don't use XHR
            }
        }
    } catch (e) {
        console.warn('Streaming open failed, falling back:', e);
    }

    request.open("GET", filename);
    request.responseType = "arraybuffer";
    // Show download progress when falling back to full download
    try {
        request.onprogress = function (e) {
            if (e && e.lengthComputable) {
                var pct = Math.min(99, Math.round(e.loaded / e.total * 100));
                updateProgress(pct, 'Downloading…');
            }
        };
    } catch(_) {}
    request.addEventListener("load", function() {
        if (request.status >= 200 && request.status < 300) {
            loadFromArrayBuffer(request.response);
        } else {
            console.warn(request.statusText, request.responseText);
        }
    });
    kthoom.loadSettings();
    setTheme();
    updateScale();
    request.send();
    initProgressClick();
    document.body.className += /AppleWebKit/.test(navigator.userAgent) ? " webkit" : "";

    $(document).keydown(keyHandler);

    $(window).resize(function() {
        updateScale();
        reloadImages();
    });

    // Open TOC menu
    $("#slider").click(function() {
        $("#sidebar").toggleClass("open");
        $("#main").toggleClass("closed");
        $(this).toggleClass("icon-menu icon-right");

        // We need this in a timeout because if we call it during the CSS transition, IE11 shakes the page ¯\_(ツ)_/¯
        setTimeout(function() {
            // Focus on the TOC or the main content area, depending on which is open
            $("#main:not(.closed) #mainContent, #sidebar.open #tocView").focus();
            scrollTocToActive();
            setTimeout(scrollTocToActive, 200);
        }, 500);
    });

    // Open Settings modal
    $("#setting").click(function() {
        $("#settings-modal").toggleClass("md-show");
    });

    // On Settings input change
    $("#settings input").on("change", function() {
        // Get either the checked boolean or the assigned value
        var value = this.type === "checkbox" ? this.checked : this.value;

        // If it's purely numeric, parse it to an integer
        value = /^\d+$/.test(value) ? parseInt(value) : value;

        settings[this.name] = value;

        if(["hflip", "vflip", "rotateTimes"].includes(this.name)) {
            reloadImages();
        } else if(this.name === "direction") {
            return updateProgress();
        }

        updatePage();
        updateScale();
    });

    // Close modal
    $(".closer, .overlay").click(function() {
        $(".md-show").removeClass("md-show");
		$("#mainContent").focus(); // focus back on the main container so you use up/down keys without having to click on it
    });

    // TOC thumbnail pagination (fallback path)
    $("#thumbnails").off('click.__kthoomThumb').on('click.__kthoomThumb', 'a', function(ev){
        ev.preventDefault();
        var page = $(this).data("page");
        if (typeof page === 'number') { currentImage = page - 1; updatePage(); }
    });

    // Fullscreen mode (fallback-aware)
    (function(){
        var $button = $("#fullscreen");
        var canFullscreen = (typeof screenfull !== "undefined" && screenfull && screenfull.isEnabled);
        $button.off('click.__fs').on('click.__fs', function() {
            if (canFullscreen) {
                screenfull.toggle();
            } else {
                // Pseudo fullscreen fallback: fill viewport & hide chrome
                $('body').toggleClass('pseudo-fullscreen');
                var active = $('body').hasClass('pseudo-fullscreen');
                $button.toggleClass('icon-resize-small', active).toggleClass('icon-resize-full', !active);
            }
			// Focus on main container so you can use up/down keys immediately after fullscreen
			$("#mainContent").focus();
        });
        if (canFullscreen && screenfull.raw) {
            document.addEventListener(screenfull.raw.fullscreenchange, function() {
                screenfull.isFullscreen
                    ? $button.addClass("icon-resize-small").removeClass("icon-resize-full")
                    : $button.addClass("icon-resize-full").removeClass("icon-resize-small");
            });
        }
    })();

    // Auto fullscreen if enabled: try immediately, else on first reader interaction; fallback to pseudo-fullscreen
    (function(){
        try {
            var enabled = (parseInt(settings.autoFullscreen, 10) === 1) || (settings.autoFullscreen === true);
            if (!enabled) return;
            var $button = $("#fullscreen");
            var canFullscreen = (typeof screenfull !== "undefined" && screenfull && screenfull.isEnabled);

            function pseudo(){
                $('body').addClass('pseudo-fullscreen');
                $button.addClass('icon-resize-small').removeClass('icon-resize-full');
                $("#mainContent").focus();
            }
            function cleanup(){
                var els = [document.getElementById('mainContent'), document.getElementById('main'), window];
                ['pointerdown','click','touchstart'].forEach(function(ev){
                    els.forEach(function(el){ if (el) el.removeEventListener(ev, armOnce, true); });
                });
                document.removeEventListener('keydown', armOnce, true);
            }
            function armOnce(e){
                var ig = ['setting','slider','fullscreen','closeTab'];
                if (e && e.target) {
                    for (var i = 0; i < ig.length; i++) {
                        var el = document.getElementById(ig[i]);
                        if (el && (el === e.target || (el.contains && el.contains(e.target)))) return; // ignore
                    }
                    var tb = document.getElementById('titlebar');
                    if (tb && (tb === e.target || (tb.contains && tb.contains(e.target)))) return; // ignore header
                }
                cleanup(); requestNow();
            }
            function arm(){
                var els = [document.getElementById('mainContent'), document.getElementById('main')];
                ['pointerdown','click','touchstart'].forEach(function(ev){
                    els.forEach(function(el){ if (el) el.addEventListener(ev, armOnce, true); });
                });
                document.addEventListener('keydown', armOnce, true);
            }
            function requestNow(){
                if (canFullscreen) {
                    try {
                        var p = screenfull.request(document.documentElement);
                        if (p && typeof p.then === 'function') {
                            p.then(function(){ cleanup(); $("#mainContent").focus(); }).catch(function(){ /* ignore */ });
                        }
                    } catch(_) {}
                } else {
                    pseudo();
                }
            }
            if (canFullscreen) {
                var done = false;
                try {
                    var attempt = screenfull.request(document.documentElement);
                    if (attempt && typeof attempt.then === 'function') {
                        attempt.then(function(){ done = true; cleanup(); }).catch(function(){ arm(); });
                    } else {
                        arm();
                    }
                } catch(e) {
                    arm();
                }
            } else {
                pseudo();
            }
        } catch(_) {}
    })();

    // Close tab / navigate back (always works with fallbacks)
    (function(){
        var $close = $("#closeTab");
        $close.off('click.__close').on('click.__close', function(e){
            e.preventDefault();
            closeReaderWindow();
        });
    })();

    // Focus the scrollable area so that keyboard scrolling work as expected
    $("#mainContent").focus();

    // Bind settings changes to live-update rendering
    $(document).on('change', '#settings input', function(){
        var name = this.name;
        var val;
        if (this.type === 'checkbox') {
            val = this.checked;
        } else if (this.type === 'number') {
            val = parseInt(this.value, 10) || 0;
        } else {
            // radio/text
            // try parse int, else keep string
            var iv = parseInt(this.value, 10);
            val = (''+iv === this.value) ? iv : this.value;
        }
        settings[name] = val;
        // Persist and refresh view depending on setting
        if (name === 'fitMode') {
            updateScale();
            reloadImages();
        } else if (name === 'pageDisplay') {
            pageDisplayUpdate();
            reloadImages();
        } else if (name === 'rotateTimes' || name === 'vflip' || name === 'hflip' || name === 'dipMode' || name === 'upscaleMode') {
            reloadImages();
        } else if (name === 'theme' || name === 'scrollbar' || name === 'direction' || name === 'arrow') {
            updatePage();
        }
        kthoom.saveSettings();
    });

    // Auto landscape handler
    $(window).on('resize orientationchange', function(){
        var landscape = window.innerWidth > window.innerHeight;
        var desired = landscape ? 2 : 0;
        if (settings.pageDisplay !== desired) {
            settings.pageDisplay = desired;
            pageDisplayUpdate();
            reloadImages();
            kthoom.saveSettings();
        }
    });

    // flipByPointer is defined earlier in init; duplicate removed

    $("#mainContent").swipe({
        swipeRight: function() { showLeftPage(); },
        swipeLeft: function() { showRightPage(); },
        tap: function(e, target) {
            // Handle taps on touch devices where click may be suppressed
            flipByPointer(e, target);
        },
        // Avoid blocking taps/clicks from bubbling when not handled
        allowPageScroll: "auto"
    });

    // Mouse click support
    $("#mainContent").on('click', function(e) {
        flipByPointer(e, e.target);
    });

    // Scrolling up/down will update current image if a new image is into view (for Long Strip Display)
    $("#mainContent").scroll(function(){
        var scroll = $("#mainContent").scrollTop();
        if(settings.pageDisplay === 0) {
            // Don't trigger the scroll for Single Page
        } else if(scroll > prevScrollPosition) {
            //Scroll Down
            if(currentImage + 1 < totalImages) {
                if(currentImageOffset(currentImage + 1) <= 1) {
                    currentImage++;
                    scrollTocToActive();
                    updateProgress();
                }
            }
        } else {
            //Scroll Up
            if(currentImage - 1 > -1 ) {
                if(currentImageOffset(currentImage - 1) >= 0) {
                    currentImage--;
                    scrollTocToActive();
                    updateProgress();
                }
            }
        }

        // Update scroll position
        prevScrollPosition = scroll;
    });
}

function currentImageOffset(imageIndex) {
    return $(".mainImage").eq(imageIndex).offset().top - $("#mainContent").position().top
}
