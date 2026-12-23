/* eslint-env node, es6 */
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

const code = fs.readFileSync(path.resolve(__dirname, "../../cps/static/js/kthoom.js"), "utf8");
const script = code.slice(code.indexOf("window.trackReaderActivity ="));
const epoch = 1800000000000;

function storage() {
    const data = Object.create({
        setItem(k, v) {
            this[k] = v;
        },
        removeItem(k) {
            delete this[k];
        },
        getItem(k) {
            return this[k];
        }
    });
    return data;
}

function reader({account = 7, device = "tablet", mode = "", sessionStorage = storage(), online = true,
    activityUrl = "/activity", visit = epoch * 1000} = {}) {
    const events = {};
    const observed = new Set();
    const mounted = new Set();
    const posted = [];
    let mutate, modeChange, intersect, flush;
    let time = 0;
    const on = (name, handler) => {
        events[name] = handler;
    };
    const document = {hidden: false, addEventListener: on, querySelector: () => ({value: "token"})};
    const window = {calibreDeviceType: device, addEventListener: on, setInterval: (f) => {
        flush = f;
    }};
    class IntersectionObserver {
        constructor(cb) {
            intersect = cb;
        }
        observe(canvas) {
            observed.add(canvas);
        }
        unobserve(canvas) {
            observed.delete(canvas);
        }
        disconnect() {
            observed.clear();
        }
    }
    window.IntersectionObserver = IntersectionObserver;
    class MutationObserver {
        constructor(cb) {
            this.cb = cb;
        }
        observe(target, options) {
            if (options.subtree) mutate = this.cb;
            else modeChange = this.cb;
        }
    }
    const env = {window, document, sessionStorage, IntersectionObserver, MutationObserver, totalImages: 90,
        getElem: () => ({classList: {contains: (s) => mode === s}, querySelectorAll: () => mounted}),
        navigator: {onLine: online}, URLSearchParams, Date: {now: () => epoch + time + 500000},
        performance: {now: () => time, getEntriesByType: () => [{responseStart: 0}]},
        fetch: async (url, options) => {
            const packet = Object.fromEntries(options.body);
            posted.push({...packet, segments: JSON.parse(packet.segments), priority: options.priority});
            return {status: 201};
        }};
    vm.runInNewContext(script, env);
    window.trackReaderActivity({readerPreferences: {account}, progressRevision: "rev", bookId: 17,
        archiveType: "cbz", readerVisit: visit, activityUrl});
    return {
        posted, events, observed, flush, env,
        at(ms) {
            time = ms;
        },
        change(name) {
            mode = name;
            modeChange();
        },
        mount(page, width = 1000) {
            const canvas = {nodeType: 1, isConnected: true, dataset: {page: String(page - 1)}, width};
            mounted.add(canvas);
            mutate([{addedNodes: [canvas], removedNodes: []}]);
            return canvas;
        },
        render(canvas) {
            canvas.width = 1000;
            mutate([{target: canvas, type: "attributes"}]);
        },
        remove(canvas) {
            mounted.delete(canvas);
            canvas.isConnected = false;
            mutate([{addedNodes: [], removedNodes: [canvas]}]);
        },
        show(canvas, ratio = 1, height = 1000) {
            intersect([{target: canvas, boundingClientRect: {height}, rootBounds: {height: 1000},
                intersectionRect: {height: ratio * height}, intersectionRatio: ratio}]);
        },
        hide(hidden) {
            document.hidden = hidden;
            events.visibilitychange();
        }
    };
}

test("strip requires visible rendered pixels, skips placeholders, prefetch and rapid seeks", () => {
    const r = reader({mode: "long-strip"});
    const first = r.mount(1, 1);
    assert.equal(r.observed.has(first), false);
    r.mount(7);
    r.at(5000);
    r.render(first);
    assert.ok(r.observed.has(first));
    r.show(first, 0.5);
    r.at(5499);
    r.remove(first);
    assert.equal(r.observed.has(first), false);
    const page = r.mount(19);
    r.show(page);
    r.at(9000);
    r.show(page, 0);
    r.at(9500);
    r.flush();
    assert.deepEqual(r.posted[0].segments, [[epoch + 5499, epoch + 9000, [19]]]);
    assert.equal(r.posted[0].mode, "strip");
    assert.equal(r.posted[0].priority, "low");
});

test("strip ignores marginal next-page pixels but records tall images", () => {
    const r = reader({mode: "long-strip"});
    r.show(r.mount(4), 0.04, 20000);
    r.show(r.mount(5), 0.49);
    r.show(r.mount(6), 0.02, 20000);
    r.at(2000);
    r.flush();
    assert.deepEqual(r.posted[0].segments, [[epoch, epoch + 2000, [4]]]);
});

test("spread, hide, resume, idle and reactivation use foreground intervals only", async () => {
    const r = reader({mode: "two-pages"});
    const page = r.mount(2);
    r.show(page);
    r.show(r.mount(3));
    r.at(2000);
    r.hide(true);
    r.events.pagehide();
    assert.deepEqual(r.posted[0].segments, [[epoch, epoch + 2000, [2, 3]]]);
    assert.equal(r.posted[0].device, "tablet");
    assert.equal(r.posted[0].mode, "double");
    r.mount(10);
    assert.equal(r.observed.size, 0);
    r.at(50000);
    r.hide(false);
    r.show(page);
    r.at(250000);
    r.events.keydown();
    r.at(252000);
    r.events.pagehide();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(r.posted[1].segments, [
        [epoch + 50000, epoch + 95000, [2]], [epoch + 250000, epoch + 252000, [2]]
    ]);
});

test("batch boundary keeps sub-second tail without advancing idle cutoff", async () => {
    const r = reader();
    r.show(r.mount(8));
    r.at(30000);
    r.flush();
    r.at(30200);
    r.events.pagehide();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(r.posted[1].segments, [[epoch + 29500, epoch + 30200, [8]]]);
});

test("fast comic flips qualify from 500 ms but seek and hidden frames do not", () => {
    const r = reader();
    let time = 0;
    for (const [index, dwell] of [250, 499, 500, 800, 999, 1000].entries()) {
        const page = r.mount(index + 1);
        r.show(page);
        time += dwell;
        r.at(time);
        r.remove(page);
    }
    r.hide(true);
    r.show(r.mount(7));
    r.at(20000);
    r.flush();
    assert.deepEqual(r.posted[0].segments.map(([a, b, pages]) => [b - a, pages]),
        [[500, [3]], [800, [4]], [999, [5]], [1000, [6]]]);
});

test("opt-out creates no queue or handlers", () => {
    const r = reader({activityUrl: ""});
    assert.equal(typeof r.flush, "undefined");
    assert.deepEqual(r.events, {});
});

test("a retained canvas switches reading mode even when its visibility ratio is unchanged", async () => {
    const r = reader();
    const page = r.mount(2);
    r.show(page);
    r.at(900);
    r.change("two-pages");
    r.show(page);
    r.show(r.mount(3));
    r.at(1700);
    r.flush();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(r.posted.map(({mode, segments}) => [mode, segments]), [
        ["single", [[epoch, epoch + 900, [2]]]],
        ["double", [[epoch + 900, epoch + 1700, [2, 3]]]]
    ]);
});

test("expired CSRF retries once and preserves an unacknowledged batch", async () => {
    const sessionStorage = storage();
    const r = reader({sessionStorage});
    const attempts = [];
    r.env.fetch = async (url, options) => {
        if (options.headers) {
            assert.equal(options.headers["X-Reader-Account"], "7");
            return {ok: true, json: async () => ({token: "renewed"})};
        }
        attempts.push(Object.fromEntries(options.body));
        return {status: 400};
    };
    r.show(r.mount(2));
    r.at(2300);
    r.flush();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(attempts.length, 2);
    assert.equal(attempts[1]["csrf_token"], "renewed");
    assert.equal(attempts[1].sequence, attempts[0].sequence);
    assert.equal(Object.keys(sessionStorage).length, 1);
    const reopened = reader({sessionStorage});
    await reopened.events.online();
    assert.equal(reopened.posted.length, 1);
    assert.equal(Object.keys(sessionStorage).length, 0);
});

test("reopen replays a lost ACK and dispatches the fresh pagehide batch before it resolves", async () => {
    const sessionStorage = storage();
    const previous = reader({sessionStorage, online: false});
    previous.show(previous.mount(1));
    previous.at(1200);
    previous.events.pagehide();
    const current = reader({sessionStorage, visit: (epoch + 2000) * 1000});
    assert.equal(current.posted.length, 1);
    current.show(current.mount(2));
    current.at(800);
    current.events.pagehide();
    assert.deepEqual(current.posted.map((item) => item.segments[0][2]), [[1], [2]]);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(current.posted.length, 2);
    assert.equal(Object.keys(sessionStorage).length, 0);
});

test("reconnect and same-tab replay retain identity without cross-account submission", async () => {
    const sessionStorage = storage();
    const first = reader({sessionStorage, online: false});
    first.show(first.mount(9));
    first.at(2000);
    first.events.pagehide();
    assert.equal(first.posted.length, 0);
    assert.equal(Object.keys(sessionStorage).length, 1);
    assert.ok(!JSON.stringify(sessionStorage).includes("token"));
    const other = reader({sessionStorage, account: 8});
    await other.events.online();
    assert.equal(other.posted.length, 0);
    const again = reader({sessionStorage});
    await again.events.online();
    await again.events.online();
    assert.equal(again.posted.length, 1);
    assert.equal(again.posted[0].account, "7");
    assert.equal(again.posted[0].sequence, "1");
    assert.deepEqual(again.posted[0].segments, [[epoch, epoch + 2000, [9]]]);
    assert.equal(Object.keys(sessionStorage).length, 0);
});
