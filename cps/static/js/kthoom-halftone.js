/* eslint-env es6 */
"use strict";

// Shared by the reader fallback and the classic render worker.
(function () {
    const TILE = 16;
    // Match a packed opaque gray pixel on either byte order.
    const OPAQUE = new Uint32Array(new Uint8Array([0, 0, 0, 255]).buffer)[0];
    const GRAY = (0xffffffff - OPAQUE) / 255;

    /**
     * Detect repeating monochrome ink at source resolution. Exclude solid
     * strokes, unidirectional hatching, transparent pixels and coloured art.
     * The scratch arrays are shared by all tiles within this invocation.
     */
    function isScreenTile(data, start, stride, darkRows, ink, packed) {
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
            let i = start + (y * stride);
            let prev = data[i + 1];
            let upper = 0;
            for (let x = 0; x < TILE; x++, i += 4) {
                const g = data[i + 1];
                if (packed[i >> 2] !== OPAQUE + (g * GRAY) && (data[i + 3] !== 255 ||
                    Math.max(data[i], g, data[i + 2]) - Math.min(data[i], g, data[i + 2]) > 8)) {
                    return false;
                }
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
        return horizontal >= 56 && vertical >= 56 &&
            Math.max(slash, backslash) <= (4 * Math.min(slash, backslash)) + 16 &&
            Math.max(ink[0], ink[1], ink[2], ink[3]) -
            Math.min(ink[0], ink[1], ink[2], ink[3]) <= 64 * 52;
    }

    /** Apply the [1,2,1]² / 16 low pass with 0–75% weight over a 4px feather. */
    function filterTile(data, gray, width, offset, mask, k, stride) {
        const left = mask[k - 1];
        const right = mask[k + 1];
        const top = mask[k - stride];
        const bottom = mask[k + stride];
        for (let y = 0; y < TILE; y++) {
            const dy = Math.min(4, top ? 4 : y, bottom ? 4 : 15 - y);
            if (!dy) {
                continue;
            }
            for (let x = 0; x < TILE; x++) {
                const weight = Math.min(dy, left ? 4 : x, right ? 4 : 15 - x);
                if (!weight) {
                    continue;
                }
                const i = offset + (y * width) + x;
                const u = i - width;
                const d = i + width;
                const sides = gray[i - 1] + gray[i + 1] + gray[u] + gray[d];
                const corners = gray[u - 1] + gray[u + 1] + gray[d - 1] + gray[d + 1];
                const delta = (((corners + (2 * sides) - (12 * gray[i])) * 3 * weight) + 128) >> 8;
                // Preserve the slight chroma of near-neutral compressed pixels.
                data[i * 4] += delta;
                data[(i * 4) + 1] += delta;
                data[(i * 4) + 2] += delta;
            }
        }
    }

    /**
     * Process complete tiles in a mutable ImageData, returning the tile count.
     * Optional row bounds let workers supply a read-only halo on each side.
     * Incomplete tiles remain untouched, as do masks lacking neighbours.
     */
    function descreenTiles(imageData, firstRow = 0, endRow = imageData.height) {
        const {width, height, data} = imageData;
        const cols = Math.floor(width / TILE);
        const rows = Math.floor(height / TILE);
        if (cols < 2 || rows < 2) {
            return 0;
        }
        const stride = cols + 2;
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
                candidates[k] = isScreenTile(data, offset * 4, width * 4, darkRows, ink, packed);
            }
        }
        // Use the final mask for feathering, including isolated rejections.
        let count = 0;
        for (let k = stride; k < mask.length - stride; k++) {
            if (candidates[k] && (candidates[k - 1] || candidates[k + 1]) &&
                (candidates[k - stride] || candidates[k + stride])) {
                mask[k] = 1;
                const row = (Math.floor(k / stride) - 1) * TILE;
                if (row >= firstRow && row < endRow) {
                    count++;
                }
            }
        }
        if (!count) {
            return 0;
        }
        const gray = new Uint8Array(width * height);
        for (let i = 0; i < gray.length; i++) {
            gray[i] = data[(4 * i) + 1];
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

    self.kthoomHalftone = {apply: descreenTiles};
}());
