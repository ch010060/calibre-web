/* eslint-env es6 */
"use strict";

// One layout calculation for worker-decoded and fallback pages. The input
// dimensions and the resulting backing store are both in physical pixels.
self.kthoomLayout = function(view, naturalW, naturalH, limits, keys) {
    const swap = view.rotation % 2;
    const w = swap ? naturalH : naturalW;
    const h = swap ? naturalW : naturalH;
    const sx = view.width / w;
    const sy = view.height / h;
    let scale = Math.min(sx, sy);
    if (view.fitMode === keys.W) scale = sx;
    if (view.fitMode === keys.H) scale = sy;
    if (view.fitMode === keys.N) scale = Math.min(scale, 1);
    const safe = Math.min(scale, limits.edge / Math.max(w, h), Math.sqrt(limits.pixels / (w * h)));
    const width = Math.max(1, Math.floor((w * safe) + 0.00001));
    const height = Math.max(1, Math.floor((h * safe) + 0.00001));
    const nearNative = safe > 1.0001 && safe < 1.5 && view.upscaleMode === "best";
    const descreen = view.descreen && (safe < 0.9999 || nearNative);
    const tiled = descreen && (Math.max(w, h) > limits.edge || w * h > limits.pixels);
    return {width, height, scale: safe, limited: safe < scale, descreen, tiled, naturalW, naturalH,
        rawWidth: swap ? height : width, rawHeight: swap ? width : height};
};
