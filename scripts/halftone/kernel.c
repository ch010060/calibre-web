// SPDX-License-Identifier: GPL-3.0-or-later
// Source-resolution descreening. Match cps/static/js/kthoom-halftone.js.
#include <stdint.h>
#include <wasm_simd128.h>

#if !defined(__wasm_simd128__) || defined(__wasm_relaxed_simd__)
#error "Build with standard WebAssembly SIMD only"
#endif

enum { TILE = 16, MAX_PIXELS = 16 * 1024 * 1024 };
extern uint8_t __heap_base;

static inline int minimum(int a, int b) { return a < b ? a : b; }
static inline int maximum(int a, int b) { return a > b ? a : b; }

static inline int edges(v128_t a, v128_t b) {
    v128_t gap = wasm_i8x16_sub(wasm_u8x16_max(a, b), wasm_u8x16_min(a, b));
    v128_t jumps = wasm_u8x16_ge(gap, wasm_i8x16_splat(48));
    return __builtin_popcount(wasm_i8x16_bitmask(jumps));
}

// Duplicate column zero to avoid a false edge at the left boundary.
static inline v128_t left(v128_t row) {
    return wasm_i8x16_shuffle(row, row, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14);
}

// Gather two channels of eight RGBA pixels into the two halves of a vector.
// The shuffle indices have to be compile-time constants.
#define PAIR(a, b, c, d) wasm_i8x16_shuffle(a, b, \
    c, c+4, c+8, c+12, c+16, c+20, c+24, c+28, \
    d, d+4, d+8, d+12, d+16, d+20, d+24, d+28)

static inline v128_t low(v128_t a, v128_t b) {
    return wasm_i8x16_shuffle(a, b, 0, 1, 2, 3, 4, 5, 6, 7, 16, 17, 18, 19, 20, 21, 22, 23);
}

static inline v128_t high(v128_t a, v128_t b) {
    return wasm_i8x16_shuffle(a, b, 8, 9, 10, 11, 12, 13, 14, 15, 24, 25, 26, 27, 28, 29, 30, 31);
}

static int classify(const uint8_t *data, int width, uint8_t *gray) {
    if (__builtin_abs(data[0] - data[1]) > 8) return 0;
    int horizontal = 0, vertical = 0, slash = 0, backslash = 0;
    int ink[4] = {0};
    unsigned dark[TILE];
    v128_t previous = wasm_i8x16_splat(0);
    for (int y = 0; y < TILE; y++) {
        if (y == 4 && horizontal + vertical < 8) return 0;
        const uint8_t *row = data + 4 * y * width;
        v128_t a = wasm_v128_load(row);
        v128_t b = wasm_v128_load(row + 16);
        v128_t c = wasm_v128_load(row + 32);
        v128_t d = wasm_v128_load(row + 48);
        v128_t rg1 = PAIR(a, b, 0, 1), rg2 = PAIR(c, d, 0, 1);
        v128_t ba1 = PAIR(a, b, 2, 3), ba2 = PAIR(c, d, 2, 3);
        v128_t r = low(rg1, rg2), g = high(rg1, rg2);
        v128_t blue = low(ba1, ba2), alpha = high(ba1, ba2);
        v128_t hi = wasm_u8x16_max(wasm_u8x16_max(r, g), blue);
        v128_t lo = wasm_u8x16_min(wasm_u8x16_min(r, g), blue);
        v128_t color = wasm_u8x16_gt(wasm_i8x16_sub(hi, lo), wasm_i8x16_splat(8));
        v128_t translucent = wasm_i8x16_ne(alpha, wasm_i8x16_splat(-1));
        if (wasm_v128_any_true(wasm_v128_or(color, translucent))) return 0;
        wasm_v128_store(gray + y * width, g);

        // Reject eight consecutive dark pixels in either direction.
        dark[y] = wasm_i8x16_bitmask(wasm_u8x16_lt(g, wasm_i8x16_splat(48)));
        unsigned pair = dark[y] & (dark[y] >> 1);
        unsigned four = pair & (pair >> 2);
        if (four & (four >> 4)) return 0;
        if (y >= 7 && (dark[y] & dark[y-1] & dark[y-2] & dark[y-3] &
                       dark[y-4] & dark[y-5] & dark[y-6] & dark[y-7])) return 0;

        v128_t sums = wasm_u32x4_extadd_pairwise_u16x8(wasm_u16x8_extadd_pairwise_u8x16(g));
        int quadrant = y < 8 ? 0 : 2;
        ink[quadrant] += wasm_i32x4_extract_lane(sums, 0) + wasm_i32x4_extract_lane(sums, 1);
        ink[quadrant + 1] += wasm_i32x4_extract_lane(sums, 2) + wasm_i32x4_extract_lane(sums, 3);
        horizontal += edges(g, left(g));
        if (y) {
            // Both diagonal comparisons include one spurious vertical edge.
            int first = __builtin_abs(row[1] - row[1 - 4 * width]) >= 48;
            vertical += edges(g, previous);
            slash += edges(left(g), previous) - first;
            backslash += edges(g, left(previous)) - first;
        }
        previous = g;
    }
    int lightest = maximum(maximum(ink[0], ink[1]), maximum(ink[2], ink[3]));
    int darkest = minimum(minimum(ink[0], ink[1]), minimum(ink[2], ink[3]));
    if (horizontal < 56 || vertical < 56 || lightest - darkest > 64 * 52 ||
        maximum(slash, backslash) > 4 * minimum(slash, backslash) + 16) return 0;
    return minimum(255, 136 + minimum(horizontal, vertical));
}

static inline int vertical(const uint8_t *p, int width) {
    return p[-width] + 2 * p[0] + p[width];
}

// Feather against missing neighbours and round once after the separable filter.
static void smooth(uint8_t *data, int width, const uint8_t *gray, const uint8_t *mask, int stride) {
    int start = mask[-1] ? 0 : 1, end = mask[1] ? TILE : TILE - 1;
    for (int y = 0; y < TILE; y++) {
        int dy = minimum(4, minimum(mask[-stride] ? 4 : y, mask[stride] ? 4 : 15 - y));
        if (!dy) continue;
        int i = y * width + start;
        int a = vertical(gray + i - 1, width), b = vertical(gray + i, width);
        for (int x = start; x < end; x++, i++) {
            int weight = minimum(dy, minimum(mask[-1] ? 4 : x, mask[1] ? 4 : 15 - x));
            int c = vertical(gray + i + 1, width);
            int delta = ((a + 2 * b + c - 16 * gray[i]) * mask[0] * weight + 8192) >> 14;
            a = b;
            b = c;
            for (int j = 0; j < 3; j++) {
                int value = data[4 * i + j] + delta;
                data[4 * i + j] = minimum(255, maximum(0, value));
            }
        }
    }
}

// Memory layout: RGBA, original green samples, then two padded tile grids.
// The caller owns all buffers. Return -1 for an invalid invocation.
int screen(uint8_t *src, int width, int height, int first, int last, int blend) {
    if (width <= 0 || height <= 0 || width > MAX_PIXELS / height ||
        first < 0 || first % TILE || last < 0 || (blend && (blend < 136 || blend > 232))) return -1;
    int cols = width / TILE, rows = height / TILE;
    if (cols < 2 || rows < 2 || first >= last || first >= height) return 0;
    int stride = cols + 2, cells = stride * (rows + 2), pixels = width * height;
    uint64_t end = (uintptr_t)src + (uint64_t)(5 * pixels + 2 * cells);
    if ((uintptr_t)src < (uintptr_t)&__heap_base ||
        end > (uint64_t)__builtin_wasm_memory_size(0) * 65536) return -1;

    uint8_t *gray = src + 4 * pixels;
    uint8_t *candidates = gray + pixels;
    uint8_t *mask = candidates + cells;
    __builtin_memset(candidates, 0, 2 * cells);
    for (int y = 0; y < rows; y++) {
        for (int x = 0; x < cols; x++) {
            int k = (y + 1) * stride + x + 1;
            int offset = TILE * (y * width + x);
            candidates[k] = classify(src + 4 * offset, width, gray + offset);
            if (!candidates[k]) {
                // Only diagonal kernel samples can enter a rejected tile.
                int tail = offset + 15 * width;
                gray[offset] = src[4 * offset + 1];
                gray[offset + 15] = src[4 * (offset + 15) + 1];
                gray[tail] = src[4 * tail + 1];
                gray[tail + 15] = src[4 * (tail + 15) + 1];
            }
        }
    }
    int count = 0;
    for (int k = stride; k < cells - stride; k++) {
        const uint8_t *p = candidates + k;
        if (!p[0] || !(p[-1] || p[1]) || !(p[-stride] || p[stride])) continue;
        double confidence = (4 * p[0] + p[-1] + p[1] + p[-stride] + p[stride]) / 8.0;
        double dense = 192 * ((confidence - 192) / 63.0);
        double base = blend * confidence / 255.0;
        mask[k] = blend ? (int)((base > dense ? base : dense) + 0.5) : 192;
        int row = (k / stride - 1) * TILE;
        if (row >= first && row < last) count++;
    }
    if (!count) return 0;
    for (int y = first / TILE; y < rows && TILE * y < last; y++) {
        for (int x = 0; x < cols; x++) {
            int k = (y + 1) * stride + x + 1;
            int offset = TILE * (y * width + x);
            if (mask[k]) smooth(src + 4 * offset, width, gray + offset, mask + k, stride);
        }
    }
    return count;
}
