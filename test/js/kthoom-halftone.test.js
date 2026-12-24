/* eslint-env node, es6 */
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const target = {};
vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../../cps/static/js/kthoom-halftone.js"), "utf8"), {self: target});
const descreen = target.kthoomHalftone.apply;

function dots(x, y) {
    return x % 4 < 2 && y % 4 < 2 ? 0 : 255;
}

function fixture(width, height, gray = dots) {
    const data = new Uint8ClampedArray(width * height * 4);
    for (let y = 0; y < height; y++) {
        for (let x = 0; x < width; x++) {
            const i = ((y * width) + x) * 4;
            const g = gray(x, y);
            data[i] = g;
            data[i + 1] = g;
            data[i + 2] = g;
            data[i + 3] = 255;
        }
    }
    return {data, width, height};
}

test("attenuate repeating ink, preserve tone and feather the screen boundary", () => {
    const page = fixture(96, 96);
    assert.equal(descreen(page), 36);
    const pixel = (x, y) => page.data[((y * 96) + x) * 4];
    // All coordinates have the same phase of the original two-pixel dots.
    assert.equal(pixel(0, 40), 0);
    assert.ok(pixel(1, 40) > 0 && pixel(1, 40) < pixel(4, 40));
    assert.equal(pixel(4, 40), 84);
    let total = 0;
    let variation = 0;
    for (let y = 16; y < 80; y++) {
        for (let x = 16; x < 80; x++) {
            total += pixel(x, y);
            variation += Math.abs(pixel(x, y) - pixel(x + 1, y));
        }
    }
    assert.ok(Math.abs((total / 4096) - 191.25) < 0.5);
    assert.ok(variation / 4096 < 0.75 * 255 / 4);
});

test("protect chromatic, transparent and solid-stroke tiles within a screen", () => {
    for (const channel of [0, 3]) {
        const page = fixture(96, 96);
        page.data[(((33 * 96) + 33) * 4) + channel] = channel === 0 ? 100 : 128;
        const before = page.data.slice();
        assert.equal(descreen(page), 35);
        for (let y = 32; y < 48; y++) {
            const i = ((y * 96) + 32) * 4;
            assert.deepEqual(page.data.slice(i, i + 64), before.slice(i, i + 64));
        }
    }
    const ruled = fixture(96, 96, (x, y) => x === 40 || y === 40 ? 0 : dots(x, y));
    assert.equal(descreen(ruled), 25);
    assert.equal(ruled.data[((33 * 96) + 33) * 4], 0);
});

test("do not change blank areas, text strokes, diagonal hatching or isolated dots", () => {
    const pages = [
        fixture(96, 96, () => 222),
        fixture(96, 96, (x, y) => x % 9 === 1 || y % 11 === 2 ? 0 : 255),
        fixture(96, 96, (x, y) => (x + y) % 4 < 2 ? 0 : 255),
        fixture(96, 96, (x, y) => x < 16 && y < 16 ? dots(x, y) : 255),
        fixture(15, 33)
    ];
    for (const page of pages) {
        const before = page.data.slice();
        assert.equal(descreen(page), 0);
        assert.deepEqual(page.data, before);
    }
});

test("preserve the exact eight-pixel stroke cutoff across quadrant boundaries", () => {
    for (const length of [7, 8]) {
        for (const vertical of [false, true]) {
            const page = fixture(96, 96, (x, y) => {
                const along = vertical ? y : x;
                const across = vertical ? x : y;
                return across === 39 && along >= 35 && along < 35 + length ? 0 : dots(x, y);
            });
            assert.equal(descreen(page), length === 8 ? 35 : 36);
        }
    }
});

test("the light margin shortcut keeps transitions of exactly 48 gray levels", () => {
    for (const level of [207, 208]) {
        const page = fixture(64, 64, (x, y) => dots(x, y) || level);
        const unaligned = new Uint8ClampedArray(page.data.length + 1).subarray(1);
        unaligned.set(page.data);
        const expected = level === 207 ? 16 : 0;
        assert.equal(descreen(page), expected);
        assert.equal(descreen({...page, data: unaligned}), expected);
        assert.deepEqual(unaligned, page.data);
    }
});

test("adapt to scale and screen density without touching the feather boundary", () => {
    function sample(scale, pattern) {
        const page = fixture(96, 96, pattern);
        assert.equal(descreen(page, 0, 96, scale), 36);
        assert.equal(page.data[0], 0);
        return page.data[4 * ((40 * 96) + 40)];
    }
    const checker = (x, y) => (x + y) % 2 ? 255 : 0;
    assert.ok(sample(0.4, dots) > sample(0.95, dots));
    assert.ok(sample(0.95, checker) > sample(0.95, dots));
    assert.equal(sample(1.08, checker), sample(void 0, checker));
});

test("banded worker reads match a single pass, including odd sizes and seams", () => {
    const page = fixture(83, 791, (x, y) => y === 390 && x < 32 ? 0 : dots(x, y));
    const original = page.data.slice();
    const expected = descreen(page);
    const bytes = page.width * 4;
    let count = 0;
    for (let y = 0; y < page.height; y += 384) {
        const top = Math.max(0, y - 32);
        const end = Math.min(page.height, y + 416);
        const data = original.slice(top * bytes, end * bytes);
        count += descreen({width: page.width, height: end - top, data}, y - top, y - top + 384);
        const offset = (y - top) * bytes;
        assert.deepEqual(data.slice(offset, offset + (384 * bytes)), page.data.slice(y * bytes, (y + 384) * bytes));
    }
    assert.equal(count, expected);
});

test("a rejected diagonal still supplies the original corner to both filter passes", () => {
    const page = fixture(64, 64, (x, y) => x < 16 && y < 16 ? 255 : dots(x, y));
    assert.equal(descreen(page), 15);
    const corner = ((16 * 64) + 16) * 4;
    assert.deepEqual(Array.from(page.data.subarray(corner, corner + 4)), [84, 84, 84, 255]);
});

test("repeated tiles match the scalar path, including a single late colour or alpha difference", () => {
    for (const [channel, value, count] of [[0, 247, 30], [2, 246, 29], [3, 254, 29]]) {
        const page = fixture(97, 81);
        const tail = ((47 * page.width) + 47) * 4;
        page.data[tail + channel] = value;
        // Misaligned storage cannot use word comparisons or copy a previous tile.
        const bytes = new Uint8ClampedArray(page.data.length + 1).subarray(1);
        bytes.set(page.data);
        assert.equal(descreen(page, 0, page.height, 0.54), count);
        assert.equal(descreen({...page, data: bytes}, 0, page.height, 0.54), count);
        assert.deepEqual(page.data, bytes);
        if (count === 29) assert.equal(page.data[tail + channel], value);
    }
});

test("a cancellation at the last tile yield releases scratch and discards the result", async () => {
    const context = {
        clearRect() {}, drawImage() {}, save() {}, beginPath() {}, rect() {}, clip() {}, restore() {},
        getImageData: () => fixture(32, 32), putImageData() {}
    };
    let time = 0;
    const worker = {};
    vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../../cps/static/js/kthoom-halftone.js"), "utf8"),
        {self: worker, performance: {now: () => time += 15}, setTimeout});
    const bitmap = {width: 32, height: 32};
    const output = {width: 16, height: 16, getContext: () => context};
    const scratch = {getContext: () => context};
    const job = {algorithm: "native"};
    await assert.rejects(worker.kthoomHalftone.drawTiled(bitmap, output, scratch, job, null, async () => {
        job.cancelled = true;
    }), /Cancelled/);
    assert.equal(scratch.width, 0);
});

test("only iOS workers crop tiles, release each crop and fall back once per page", async () => {
    const bitmap = {width: 32, height: 1600};
    for (const mode of ["local", "desktop", "crop", "reject", "drawError", "cancel"]) {
        const job = {algorithm: "native"};
        if (mode !== "local") job.limits = {source: mode === "desktop" ? "default-conservative" : "ios-conservative"};
        const crops = [];
        const draws = [];
        let closed = 0;
        const worker = {
            async createImageBitmap(source, ...rect) {
                crops.push([source, ...rect]);
                if (mode === "reject") throw new Error("Unsupported crop");
                if (mode === "cancel") job.cancelled = true;
                return {close: () => closed++};
            }
        };
        vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../../cps/static/js/kthoom-halftone.js"), "utf8"),
            {self: worker, performance: {now: () => 0}});
        const context = {
            clearRect() {}, save() {}, beginPath() {}, rect() {}, clip() {}, restore() {},
            getImageData: () => fixture(32, 32), putImageData() {},
            drawImage(source, ...rect) {
                if (source !== bitmap && mode === "drawError") throw new Error("Invalid crop");
                draws.push(source === bitmap ? rect.slice(0, 4) : rect);
            }
        };
        const scratch = {getContext: () => context};
        const output = {width: 16, height: 800, getContext: () => ({...context, drawImage() {}})};
        const result = worker.kthoomHalftone.drawTiled(bitmap, output, scratch, job);
        const rects = [[0, 0, 32, 832], [0, 704, 32, 896], [0, 1472, 32, 128]];
        if (mode === "cancel") {
            await assert.rejects(result, /Cancelled/);
            assert.deepEqual(draws, []);
        } else {
            await result;
            assert.deepEqual(draws, mode === "crop" ? [[0, 0], [0, 0], [0, 0]] : rects);
        }
        const attempts = {local: 0, desktop: 0, crop: 3, reject: 1, drawError: 1, cancel: 1};
        assert.deepEqual(crops, rects.slice(0, attempts[mode]).map((rect) => [bitmap, ...rect]));
        assert.equal(closed, mode === "reject" ? 0 : attempts[mode]);
        assert.equal(scratch.width, 0);
    }
});
