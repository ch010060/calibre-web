/* eslint-env node, es6 */
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const dir = path.resolve(__dirname, "../../cps/static/js");
const source = fs.readFileSync(path.join(dir, "kthoom-halftone.js"), "utf8");
const bytes = fs.readFileSync(path.join(dir, "kthoom-halftone.wasm"));
const fetchModule = async () => ({ok: true, arrayBuffer: async () => bytes});

function filter(options = {}) {
    const self = {};
    vm.runInNewContext(source, Object.assign({self, fetch: fetchModule, WebAssembly}, options));
    return self.kthoomHalftone;
}

function page(width, height, seed) {
    const data = new Uint8ClampedArray(4 * width * height);
    for (let y = 0; y < height; y++) {
        for (let x = 0; x < width; x++) {
            const i = 4 * ((y * width) + x);
            const dot = x % 4 < 2 && y % 4 < 2;
            const g = dot ? seed % 44 : 255 - (seed % 42);
            data[i] = data[i + 1] = data[i + 2] = g;
            data[i + 3] = 255;
        }
    }
    if (seed % 3 === 1) data[0] = 224;
    if (seed % 5 === 2) data[3] = 127;
    return {width, height, data};
}

const reference = filter();
function compare(candidate, image, first, last, scale) {
    const copy = Object.assign({}, image, {data: image.data.slice()});
    const expected = reference.apply(copy, first, last, scale);
    assert.equal(candidate.apply(image, first, last, scale), expected);
    assert.equal(Buffer.compare(Buffer.from(copy.data.buffer), Buffer.from(image.data.buffer)), 0);
}

test("SIMD preserves JS counts and RGBA across band edges, halos and tiled crops", async () => {
    const fast = filter();
    await fast.loadWasm("kernel");
    const cases = [[17, 59], [63, 67], [96, 96], [213, 111], [2176, 896], [4096, 448]];
    for (const [width, height] of cases) {
        for (const seed of [0, 1, 2]) {
            const scale = [0, 0.72, 1.02][seed];
            compare(fast, page(width, height, seed), 0, height, scale);
            if (height > 64) compare(fast, page(width, height, seed), 32, height - 32, scale);
        }
    }
    assert.equal(fast.wasmBands, 30);
});

test("unavailable SIMD, network errors and corrupt modules leave the JS filter active", async () => {
    for (const options of [
        {WebAssembly: void 0}, {WebAssembly: {validate: () => false}},
        {fetch: () => Promise.reject(new Error("Offline"))},
        {fetch: async () => ({ok: false})},
        {fetch: async () => ({ok: true, arrayBuffer: async () => new Uint8Array(8)})},
        {WebAssembly: {validate: () => true, instantiate: () => Promise.reject(new Error("CSP"))}}
    ]) {
        const candidate = filter(options);
        await candidate.loadWasm("kernel");
        compare(candidate, page(96, 96, 0), 0, 96, 0.7);
        assert.equal(candidate.wasmBands, 0);
    }
});

test("a failed kernel cannot leak partial writes, and subsequent bands stay on JS", async () => {
    let calls = 0;
    const memory = new WebAssembly.Memory({initial: 1});
    const mock = {memory, "__heap_base": {value: 0}, screen() {
        calls++;
        new Uint8Array(memory.buffer).fill(0);
        throw new Error("Trap");
    }};
    const candidate = filter({WebAssembly: {
        validate: () => true,
        instantiate: async () => ({instance: {exports: mock}})
    }});
    await candidate.loadWasm("kernel");
    for (let i = 0; i < 2; i++) compare(candidate, page(96, 96, i), 0, 96, 0.72);
    assert.equal(calls, 1);
    assert.equal(candidate.wasmBands, 0);
});

test("a growth failure or rejected band retries without losing the original pixels", async () => {
    for (const maximum of [0, 1]) {
        const memory = new WebAssembly.Memory({initial: 0, maximum});
        let rejected = false;
        const mock = {memory, "__heap_base": {value: 0}, screen: () => {
            rejected = true;
            return -1;
        }};
        const candidate = filter({WebAssembly: {
            validate: () => true,
            instantiate: async () => ({instance: {exports: mock}})
        }});
        await candidate.loadWasm("kernel");
        compare(candidate, page(96, 96, 0), 0, 96, 0.72);
        assert.equal(rejected, maximum === 1);
        assert.equal(candidate.wasmBands, 0);
    }
});
