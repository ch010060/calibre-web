/* eslint-env node, es6 */
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

const source = (name) => fs.readFileSync(path.resolve(__dirname, "../../cps/static/js/" + name), "utf8");

test("switching to spreads waits for cancelled native decodes before adding a worker", async () => {
    const pending = [];
    const workers = [];
    class Worker {
        constructor(url) {
            workers.push(this);
            const self = {
                location: url,
                postMessage: (data) => this.onmessage({data})
            };
            vm.runInNewContext(source("kthoom-render-worker.js"), {
                self, URL, performance, importScripts() {},
                createImageBitmap: () => new Promise((resolve, reject) => {
                    pending.push({resolve, reject});
                })
            });
            this.postMessage = (data) => self.onmessage({data});
        }
    }
    const env = {
        window: {Worker, OffscreenCanvas: true}, Worker, URL, performance, setTimeout, clearTimeout,
        location: {href: "https://example.org/"}, calibre: {renderWorker: "worker.js"},
        navigator: {deviceMemory: 8, hardwareConcurrency: 8},
        kthoomRenderStats: {cacheBudget: 256 * 1048576}, kthoom: {},
        getSafeCanvasLimits: () => ({edge: 8192}), canUseImageBitmap: () => true,
        releaseImageFileData() {}
    };
    vm.runInNewContext(source("kthoom-renderer.js"), env);
    function start(pageDisplay) {
        const job = {view: {pageDisplay}, capacity: {parallel: 2, paired: true}};
        const result = assert.rejects(env.comicRenderer.render(job, {blob: {}}), /Cancelled/);
        return () => {
            job.cancelled = true;
            job.cancelWorker();
            return result;
        };
    }
    const cancelPair = (display) => {
        const pair = [start(display), start(display)];
        return Promise.all(pair.map((cancel) => cancel()));
    };
    await cancelPair(1);
    assert.equal(pending.length, 2);
    await cancelPair(2);
    assert.equal(pending.length, 2);
    pending.shift().resolve({close() {}});
    pending.shift().reject(new Error("Decode failed"));
    await new Promise(setImmediate);
    await cancelPair(2);
    assert.equal(workers.length, 2);
    assert.equal(pending.length, 2);
});
