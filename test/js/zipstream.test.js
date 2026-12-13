"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const zlib = require("node:zlib");

const script = new vm.Script(fs.readFileSync(require.resolve("../../cps/static/js/compress/zipstream.js"), "utf8"));

// Keep the local header outside the suffix range, including for deflated fixtures.
function zip(data, { deflate = false, zip64 = false } = {}) {
    const name = Buffer.from("001.avif");
    const payload = deflate ? zlib.deflateRawSync(data) : data;
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50);
    local.writeUInt16LE(deflate ? 8 : 0, 8);
    local.writeUInt32LE(payload.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(name.length, 26);
    const body = Buffer.concat([local, name, payload, Buffer.alloc(66000)]);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50);
    local.copy(central, 6, 4, 30);
    const directory = Buffer.concat([central, name]);
    const end = Buffer.alloc(22);
    end.writeUInt32LE(0x06054b50);
    end.writeUInt16LE(1, 8);
    end.writeUInt16LE(1, 10);
    end.writeUInt32LE(directory.length, 12);
    end.writeUInt32LE(body.length, 16);
    if (!zip64) return Buffer.concat([body, directory, end]);
    const record = Buffer.alloc(56);
    record.writeUInt32LE(0x06064b50);
    record.writeUInt32LE(44, 4);
    record.writeUInt32LE(1, 24);
    record.writeUInt32LE(1, 32);
    record.writeUInt32LE(directory.length, 40);
    record.writeUInt32LE(body.length, 48);
    const locator = Buffer.alloc(20);
    locator.writeUInt32LE(0x07064b50);
    locator.writeUInt32LE(body.length + directory.length, 8);
    locator.writeUInt32LE(1, 16);
    end.fill(255, 8, 20);
    return Buffer.concat([body, directory, record, locator, end]);
}

function reader(fetch) {
    const window = {};
    script.runInNewContext({ window, fetch, TextDecoder, Blob, Response, DecompressionStream, DOMException });
    return window.ZipStream;
}

function partial(file, range) {
    const [a, b] = range.slice(6).split("-");
    const start = a ? Number(a) : Math.max(0, file.length - Number(b));
    const end = a ? Number(b) : file.length - 1;
    return new Response(file.subarray(start, end + 1), {
        status: 206,
        headers: { "Content-Range": `bytes ${start}-${end}/${file.length}` }
    });
}

function read(entry, signal) {
    return new Promise((resolve, reject) => {
        entry.readData((ab, error) => error ? reject(error) : resolve(Buffer.from(ab)), signal);
    });
}

test("a 200 fallback is downloaded only once per archive, including after a 416", async () => {
    const requests = [];
    const api = reader(async (url, options) => {
        requests.push(url);
        if (url === "second" && options?.headers?.Range) return new Response(null, { status: 416 });
        return new Response(zip(Buffer.from(url)));
    });
    const first = await api.open("first");
    const second = await api.open("second");
    assert.equal(String(await read(first.entries[0])), "first");
    assert.equal(String(await read(second.entries[0])), "second");
    assert.equal(String(await read(first.entries[0])), "first");
    assert.deepEqual(requests, ["first", "second", "second"]);
    const controller = new AbortController();
    controller.abort();
    await assert.rejects(read(first.entries[0], controller.signal), { name: "AbortError" });
});

test("aborting a page cancels the payload fetch and retries reuse the local header", async () => {
    const data = Buffer.from("page bytes");
    const file = zip(data);
    const ranges = [];
    const controller = new AbortController();
    const api = reader(async (url, { headers, signal }) => {
        ranges.push(headers.Range);
        if (headers.Range.startsWith("bytes=38-") && !controller.signal.aborted) {
            assert.equal(signal, controller.signal);
            return new Promise((resolve, reject) => {
                signal.addEventListener("abort", () => reject(signal.reason));
                controller.abort();
            });
        }
        return partial(file, headers.Range);
    });
    const { entries } = await api.open("book");
    await assert.rejects(read(entries[0], controller.signal), { name: "AbortError" });
    assert.deepEqual(await read(entries[0]), data);
    assert.deepEqual(await read(entries[0]), data);
    assert.equal(ranges.filter((range) => range === "bytes=0-29").length, 1);
    const count = ranges.length;
    await assert.rejects(read(entries[0], controller.signal), { name: "AbortError" });
    assert.equal(ranges.length, count);
});

test("ZIP64 locator offsets and raw deflate work with partial responses", async () => {
    const data = Buffer.from("deflated bytes".repeat(512));
    const file = zip(data, { deflate: true, zip64: true });
    const api = reader(async (url, { headers }) => partial(file, headers.Range));
    const book = await api.open("zip64");
    assert.equal(book.requiresDecompressionStream, true);
    assert.deepEqual(await read(book.entries[0], new AbortController().signal), data);
    assert.deepEqual(await read(book.entries[0], null), data);
});

test("a cancelled header does not poison the next page read", async () => {
    const data = Buffer.from("retry after abort");
    const file = zip(data);
    const controller = new AbortController();
    const ranges = [];
    const api = reader(async (url, { headers, signal }) => {
        ranges.push(headers.Range);
        if (signal) controller.abort();
        return partial(file, headers.Range);
    });
    const book = await api.open("book");
    assert.equal(ranges.length, 1, "directory is already in the suffix");
    await assert.rejects(read(book.entries[0], controller.signal), { name: "AbortError" });
    assert.equal(ranges.length, 2, "payload not requested after cancellation");
    assert.deepEqual(await read(book.entries[0]), data);
});
