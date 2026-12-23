// Bump the worker when offline.html changes so installed clients refresh the page.
const CACHE_NAME = "calibre-web-offline-v3";
const OFFLINE_URL = "/static/offline.html";

async function installOfflinePage() {
    const page = await fetch(OFFLINE_URL, {credentials: "omit", redirect: "error", cache: "reload"});
    if (page.status !== 200 || !/^text\/html\b/i.test(page.headers.get("Content-Type")) ||
            /private|no-store/i.test(page.headers.get("Cache-Control"))) {
        throw new Error("Invalid offline page");
    }
    const cache = await caches.open(CACHE_NAME);
    await cache.put(OFFLINE_URL, page);
}

self.addEventListener("install", (event) => {
    // Retire the old cache-first worker even if storage or the fallback is unavailable.
    event.waitUntil(installOfflinePage().catch(() => null).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
    event.waitUntil(Promise.all([caches.delete("calibre-web-v2").catch(() => false), self.clients.claim()]));
});

async function offlinePage() {
    const page = await caches.match(OFFLINE_URL, {cacheName: CACHE_NAME}).catch(() => null);
    return page || new Response("無法連線至書庫。請檢查網路後重新整理。", {
        status: 503,
        headers: {"Content-Type": "text/plain; charset=utf-8"}
    });
}

// WebKit re-fetches these worker imports on every book open even with immutable HTTP headers.
// Keep one slot per path, but serve it only when the stored response URL matches the full version.
async function renderAsset(event, path) {
    const request = event.request;
    const cached = await caches.match(path, {cacheName: CACHE_NAME}).catch(() => null);
    if (cached && cached.url === request.url) return cached;

    const response = await fetch(request);
    const policy = response.headers.get("Cache-Control") || "";
    const type = response.headers.get("Content-Type") || "";
    const expected = path.endsWith(".wasm") ? /^application\/wasm\b/i : /^(text|application)\/javascript\b/i;
    if (response.status === 200 && response.url === request.url && !response.redirected &&
            expected.test(type) && /\bpublic\b/i.test(policy) && /\bimmutable\b/i.test(policy) &&
            !/private|no-store|no-cache/i.test(policy) && !response.headers.has("Vary")) {
        const copy = response.clone();
        event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.put(path, copy)).catch(() => null));
    }
    return response;
}

self.addEventListener("fetch", (event) => {
    const request = event.request;
    if (request.method !== "GET" || request.headers.has("Range")) return;
    const url = new URL(request.url);
    if (url.origin !== self.location.origin) return;
    if (request.mode === "navigate" && request.destination === "document") {
        event.respondWith(fetch(request).catch(offlinePage));
    } else if (/^\/static\/js\/kthoom-(halftone\.js|layout\.js|halftone\.wasm)$/.test(url.pathname) &&
            /^\?q=[a-f0-9]{7,8}$/.test(url.search) && request.cache === "default") {
        event.respondWith(renderAsset(event, url.pathname));
    }
});
