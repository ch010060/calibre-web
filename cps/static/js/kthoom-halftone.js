/* eslint-env es6 */
"use strict";

// Shared by the reader fallback and the classic render worker.
(function () {
    const TILE = 16;
    let kernel = null;
    let wasmBands = 0;

    /** Optional worker optimization. Never make a frame wait for the download. */
    async function loadWasm(url) {
        try {
            if (typeof WebAssembly === "undefined") return;
            const response = await fetch(url);
            if (!response.ok) return;
            const moduleBytes = await response.arrayBuffer();
            // Validate the actual SIMD module, including its bulk memory instructions.
            if (!WebAssembly.validate(moduleBytes)) return;
            const {instance} = await WebAssembly.instantiate(moduleBytes);
            kernel = instance.exports;
        } catch (error) {
            // Older browsers, a blocked request or CSP can all leave us on JS.
            kernel = null;
        }
    }

    /** The worker serializes bands. Keep one reusable scratch buffer per worker. */
    function filterBand(data, width, height, firstRow, endRow, blend) {
        const {memory, screen} = kernel;
        const start = kernel.__heap_base.value;
        const cells = (Math.floor(width / TILE) + 2) * (Math.floor(height / TILE) + 2);
        // RGBA, green samples and two padded masks. See scripts/halftone/kernel.c.
        const needed = start + (5 * width * height) + (2 * cells);
        if (needed > memory.buffer.byteLength) {
            memory.grow(Math.ceil((needed - memory.buffer.byteLength) / 65536));
        }
        const scratch = new Uint8Array(memory.buffer, start, data.length);
        scratch.set(data);
        const count = screen(start, width, height, firstRow, endRow, blend);
        if (count < 0) throw new Error("Invalid descreen band");
        // Publish only after success so a trap can retry the original input on JS.
        if (count) data.set(scratch);
        wasmBands++;
        return count;
    }

    // Match a packed opaque gray pixel on either byte order.
    const OPAQUE = new Uint32Array(new Uint8Array([0, 0, 0, 255]).buffer)[0];
    const GRAY = (0xffffffff - OPAQUE) / 255;

    /**
     * Detect repeating monochrome ink at source resolution. Exclude solid
     * strokes, unidirectional hatching, transparent pixels and coloured art.
     * The scratch arrays are shared by all tiles within this invocation.
     */
    function isScreenTile(data, start, stride, darkRows, ink, packed, gray) {
        let horizontal = 0;
        let vertical = 0;
        let slash = 0;
        let backslash = 0;
        // Skip coloured art on the first pixel.
        if (Math.abs(data[start] - data[start + 1]) > 8) return false;
        // Values in [208, 255] cannot differ by 48 in the first four rows.
        let flat = true;
        for (let y = 0; y < 4 && flat; y++) {
            const row = start + (y * stride);
            for (let i = row + 1; i < row + 64; i += 4) {
                if (data[i] < 208) {
                    flat = false;
                    break;
                }
            }
        }
        if (flat) return false;
        ink.fill(0);

        for (let y = 0; y < TILE; y++) {
            // A blank leading band typically indicates a margin or type edge.
            if (y === 4 && horizontal + vertical < 8) {
                return false;
            }
            let dark = 0;
            let sum = 0;
            let chroma = 0;
            let i = start + (y * stride);
            let prev = data[i + 1];
            let upper = 0;
            for (let x = 0; x < TILE; x++, i += 4) {
                const g = data[i + 1];
                // A single mismatch flags the whole row for the slower
                // alpha and near-neutral checks. Keep original green samples
                // during this pass so filtering never rereads modified pixels.
                chroma |= packed[i >> 2] ^ (OPAQUE + (g * GRAY));
                gray[i >> 2] = g;
                dark |= Number(g < 48) << x;
                sum += g;
                if (x === 7) {
                    ink[(y >> 3) * 2] += sum;
                    sum = 0;
                }
                horizontal += Number(Math.abs(g - prev) >= 48);
                if (y) {
                    const above = data[i - stride + 1];
                    vertical += Number(Math.abs(g - above) >= 48);
                    if (x) {
                        backslash += Number(Math.abs(g - upper) >= 48);
                        slash += Number(Math.abs(prev - above) >= 48);
                    }
                    upper = above;
                }
                prev = g;
            }
            if (!packed.length || chroma) {
                for (let j = i - 64; j < i; j += 4) {
                    if (data[j + 3] !== 255 || Math.max(data[j], data[j + 1], data[j + 2]) -
                        Math.min(data[j], data[j + 1], data[j + 2]) > 8) return false;
                }
            }
            ink[((y >> 3) * 2) + 1] += sum;
            // Each bit represents one column. Look for eight consecutive
            // dark pixels horizontally or the same bit set in eight rows.
            darkRows[y] = dark;
            const pair = dark & (dark >> 1);
            const four = pair & (pair >> 2);
            if (four & (four >> 4)) return false;
            if (y >= 7 && (dark & darkRows[y - 1] & darkRows[y - 2] & darkRows[y - 3] &
                darkRows[y - 4] & darkRows[y - 5] & darkRows[y - 6] & darkRows[y - 7])) return false;
        }
        // Equal ink coverage in the four quadrants rejects edges and type.
        const accepted = horizontal >= 56 && vertical >= 56 &&
            Math.max(slash, backslash) <= (4 * Math.min(slash, backslash)) + 16 &&
            Math.max(ink[0], ink[1], ink[2], ink[3]) -
            Math.min(ink[0], ink[1], ink[2], ink[3]) <= 64 * 52;
        // The weaker axis limits confidence. A few transitions above the
        // threshold merit less smoothing than a dense, regular screen.
        return accepted ? Math.min(255, 136 + Math.min(horizontal, vertical)) : 0;
    }

    /** Blend the [1,2,1]² / 16 low pass over a four-pixel feather. */
    function filterTile(data, gray, width, offset, mask, k, stride) {
        const left = mask[k - 1];
        const right = mask[k + 1];
        const top = mask[k - stride];
        const bottom = mask[k + stride];
        const strength = mask[k];
        const start = left ? 0 : 1;
        const end = right ? TILE : TILE - 1;
        const inner = left && right;
        for (let y = 0; y < TILE; y++) {
            const dy = Math.min(4, top ? 4 : y, bottom ? 4 : 15 - y);
            if (!dy) {
                continue;
            }
            let i = offset + (y * width) + start;
            // Slide three vertical [1, 2, 1] sums across the row. Round
            // only once after the horizontal pass and the feather weight.
            let a = gray[i - width - 1] + (2 * gray[i - 1]) + gray[i + width - 1];
            let b = gray[i - width] + (2 * gray[i]) + gray[i + width];
            for (let x = start; x < end; x++, i++) {
                const weight = inner ? dy : Math.min(dy, left ? 4 : x, right ? 4 : 15 - x);
                const c = gray[i - width + 1] + (2 * gray[i + 1]) + gray[i + width + 1];
                const delta = (((a + (2 * b) + c - (16 * gray[i])) * strength * weight) + 8192) >> 14;
                a = b;
                b = c;
                // Preserve the slight chroma of near-neutral compressed pixels.
                data[i * 4] += delta;
                data[(i * 4) + 1] += delta;
                data[(i * 4) + 2] += delta;
            }
        }
    }

    // Exact comparison only. Never infer identical dots from sparse samples.
    function sameAsLeft(pixels, offset, width) {
        if (pixels[offset] !== pixels[offset - TILE]) return false;
        for (let y = 0; y < TILE; y++, offset += width) {
            for (let i = offset; i < offset + TILE; i++) {
                if (pixels[i] !== pixels[i - TILE]) return false;
            }
        }
        return true;
    }

    /**
     * Process complete tiles in a mutable ImageData, returning the tile count.
     * Optional row bounds let workers supply a read-only halo on each side.
     * Incomplete tiles remain untouched, as do masks lacking neighbours.
     */
    function descreenTiles(imageData, firstRow = 0, endRow = imageData.height, scale) {
        const {width, height, data} = imageData;
        const cols = Math.floor(width / TILE);
        const rows = Math.floor(height / TILE);
        if (cols < 2 || rows < 2) {
            return 0;
        }
        const stride = cols + 2;
        // Q8 blend ranges from 53% near native size to 91% at half size.
        const blend = Math.round(136 + (96 * Math.min(1, Math.max(0, (1 - scale) * 2))));
        if (kernel && width * height <= 4 * 1024 * 1024 && firstRow % TILE === 0) {
            try {
                return filterBand(data, width, height, firstRow, endRow, scale ? blend : 0);
            } catch (error) {
                kernel = null;
            }
        }
        const gray = new Uint8Array(width * height);
        const candidates = new Uint8Array(stride * (rows + 2));
        const mask = new Uint8Array(candidates.length);
        const packed = data.byteOffset % 4 === 0 ?
            new Uint32Array(data.buffer, data.byteOffset, data.byteLength / 4) : [];
        const darkRows = new Uint16Array(TILE);
        const ink = new Uint16Array(4);
        for (let y = 0; y < rows; y++) {
            let k = ((y + 1) * stride) + 1;
            for (let x = 0; x < cols; x++, k++) {
                const offset = ((y * width) + x) * TILE;
                if (candidates[k - 1] && packed.length && sameAsLeft(packed, offset, width)) {
                    candidates[k] = candidates[k - 1];
                    for (let row = offset; row < offset + (width * TILE); row += width) {
                        gray.copyWithin(row, row - TILE, row);
                    }
                    continue;
                }
                candidates[k] = isScreenTile(data, offset * 4, width * 4, darkRows, ink, packed, gray);
                if (!candidates[k]) {
                    // A rejected tile may have stopped at its first pixel.
                    // Only diagonally adjacent kernels can cross its corners:
                    // the feather excludes all other samples on this edge.
                    const tail = offset + (15 * width);
                    gray[offset] = data[(offset * 4) + 1];
                    gray[offset + 15] = data[((offset + 15) * 4) + 1];
                    gray[tail] = data[(tail * 4) + 1];
                    gray[tail + 15] = data[((tail + 15) * 4) + 1];
                }
            }
        }
        // Use the final mask for feathering, including isolated rejections.
        let count = 0;
        for (let k = stride; k < mask.length - stride; k++) {
            if (candidates[k] && (candidates[k - 1] || candidates[k + 1]) &&
                (candidates[k - stride] || candidates[k + stride])) {
                const confidence = ((4 * candidates[k]) + candidates[k - 1] + candidates[k + 1] +
                    candidates[k - stride] + candidates[k + stride]) / 8;
                // Keep the old 75% suppression on very dense screens even
                // near 1:1. Ease off on marginal detections near line art.
                const dense = Math.max(0, (confidence - 192) / 63);
                mask[k] = scale ? Math.round(Math.max(blend * confidence / 255, 192 * dense)) : 192;
                const row = (Math.floor(k / stride) - 1) * TILE;
                if (row >= firstRow && row < endRow) {
                    count++;
                }
            }
        }
        if (!count) {
            return 0;
        }

        for (let y = firstRow / TILE; y < rows && y * TILE < endRow; y++) {
            let k = ((y + 1) * stride) + 1;
            for (let x = 0; x < cols; x++, k++) {
                if (mask[k]) {
                    filterTile(data, gray, width, ((y * width) + x) * TILE, mask, k, stride);
                }
            }
        }
        return count;
    }

    /** Large scans must never require a second full-resolution canvas.
     * Sample each crop on the same global grid and clip on integer output
     * boundaries. Four extra tile rows cover detection, feather and sampling.
     */
    async function drawTiled(bitmap, target, scratch, job, makeCanvas, yieldTask) {
        const sx = target.width / bitmap.width;
        const sy = target.height / bitmap.height;
        const out = target.getContext("2d");
        const algorithm = job.view ? job.view.algorithm : job.algorithm;
        const staged = algorithm === "step" || (algorithm === "auto" && !("imageSmoothingQuality" in out));
        out.imageSmoothingQuality = "high";
        const halo = 4 * TILE;
        const stepX = 2048;
        const stepY = 768;
        const ctx = scratch.getContext("2d", {willReadFrequently: true});
        // Only worker jobs carry limits. Cropping before readback avoids repeated
        // full-image work on iOS WebKit, but adds a copy on desktop Chromium.
        let cropTiles = job.limits && job.limits.source === "ios-conservative" &&
            typeof self.createImageBitmap === "function";
        let tiles = 0;
        let lastYield = performance.now();
        try {
            for (let y = 0; y < bitmap.height; y += stepY) {
                for (let x = 0; x < bitmap.width; x += stepX) {
                    if (job.cancelled) throw new Error("Cancelled");
                    const left = Math.max(0, x - halo);
                    const top = Math.max(0, y - halo);
                    const w = Math.min(bitmap.width, x + stepX + halo) - left;
                    const h = Math.min(bitmap.height, y + stepY + halo) - top;
                    // Keep the outer edge flush with the canvas. Downsampling
                    // a subrect can pick up transparent padding outside it.
                    if (scratch.width !== w) scratch.width = w;
                    if (scratch.height !== h) scratch.height = h;
                    ctx.clearRect(0, 0, w, h);
                    if (cropTiles) {
                        let fragment;
                        try {
                            fragment = await self.createImageBitmap(bitmap, left, top, w, h);
                            if (!job.cancelled) ctx.drawImage(fragment, 0, 0);
                        } catch (error) {
                            // Avoid retrying a failed allocation on every tile of this page.
                            cropTiles = false;
                        } finally {
                            if (fragment) fragment.close();
                        }
                        if (job.cancelled) throw new Error("Cancelled");
                    }
                    if (!cropTiles) ctx.drawImage(bitmap, left, top, w, h, 0, 0, w, h);
                    const pixels = ctx.getImageData(0, 0, w, h);
                    const hits = descreenTiles(pixels, 0, h, Math.min(sx, sy));
                    if (hits) ctx.putImageData(pixels, 0, 0);
                    tiles += hits;
                    const dx = Math.round(x * sx);
                    const dy = Math.round(y * sy);
                    out.save();
                    out.beginPath();
                    out.rect(dx, dy, Math.round((x + stepX) * sx) - dx, Math.round((y + stepY) * sy) - dy);
                    out.clip();
                    // Use the global scale to choose the same number of
                    // reductions on every crop, including narrow edge crops.
                    let source = scratch;
                    for (let factor = 2; staged && factor * Math.max(sx, sy) < 1; factor *= 2) {
                        const half = makeCanvas(Math.ceil(w / factor), Math.ceil(h / factor));
                        half.getContext("2d").drawImage(source, 0, 0, half.width, half.height);
                        if (source !== scratch) source.width = 0;
                        source = half;
                        job.tiledSteps = true;
                    }
                    out.drawImage(source, left * sx, top * sy, w * sx, h * sy);
                    if (source !== scratch) source.width = 0;
                    out.restore();
                    if (performance.now() - lastYield >= 12) {
                        if (yieldTask) await yieldTask();
                        else await new Promise((resolve) => setTimeout(resolve, 0));
                        if (job.cancelled) throw new Error("Cancelled");
                        lastYield = performance.now();
                    }
                }
            }
            return tiles;
        } finally {
            scratch.width = 0;
        }
    }

    self.kthoomHalftone = {
        apply: descreenTiles,
        drawTiled,
        loadWasm,
        get wasmBands() {
            return wasmBands;
        }
    };
}());
