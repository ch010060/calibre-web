/* eslint-env es6 */
// Preferences follow the device. Layout follows the available viewport.
window.calibreDeviceType = (function () {
    "use strict";
    const ua = navigator.userAgent;
    if (/iPhone|iPod/.test(ua)) return "phone";
    // iPadOS may present a desktop user agent, including with a trackpad.
    if (/iPad/.test(ua) || ((/Macintosh/.test(ua) || navigator.platform === "MacIntel") &&
        navigator.maxTouchPoints > 1)) return "tablet";
    if (matchMedia("(pointer: coarse)").matches || /Android/.test(ua)) {
        return Math.min(screen.width, screen.height) < 600 ? "phone" : "tablet";
    }
    return "desktop";
}());
