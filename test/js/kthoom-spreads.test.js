/* eslint-env node, es6 */
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.resolve(__dirname, "../../cps/static/js/kthoom-spreads.js"), "utf8");
const spread = vm.runInNewContext(source + "\nspreadIndices");

test("before any correction the reader keeps its direction-dependent cover convention", () => {
    assert.deepEqual([...spread(0, 12, null, 0)], [0]);
    assert.deepEqual([...spread(0, 12, null, 1)], [0, 1]);
    assert.deepEqual([...spread(11, 12, null, 0)], [11]);
    assert.deepEqual([...spread(11, 12, null, 1)], [10, 11]);
});

test("whole-book and local corrections partition every page, including the cover and tail", () => {
    for (const size of [1, 2, 3, 12, 99, 256]) {
        for (const first of [1, 2]) {
            for (const cuts of [[], [2], [5, 10], [35, 62, 63, 90], [size, size + 1]]) {
                const rule = {first, cuts: cuts.filter((n) => n >= 2)};
                const groups = [];
                for (let i = 0; i < size;) {
                    const pages = [...spread(i, size, rule, 0)];
                    assert.equal(pages[0], i);
                    assert.ok(pages.length === 1 || (pages.length === 2 && pages[1] === i + 1));
                    for (const index of pages) {
                        assert.deepEqual([...spread(index, size, rule, 1)], pages);
                        if (rule.cuts.includes(index + 1)) assert.equal(pages[0], index);
                    }
                    groups.push(pages);
                    i += pages.length;
                }
                assert.equal(groups.flat().length, size);
                let cursor = size - 1;
                for (const group of groups.reverse()) {
                    assert.deepEqual([...spread(cursor, size, rule, 0)], group);
                    cursor = group[0] - 1;
                }
                assert.equal(cursor, -1);
            }
        }
    }
});
