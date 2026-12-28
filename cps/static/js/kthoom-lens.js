/* exported createReaderLens */
/* global toggleReaderControls, pageSlots, currentImage */
// Magnify the committed bitmap without another archive read or scale request.
function createReaderLens(surface, consume, blocked) {
    const trigger = document.getElementById("reader-zoom");
    const zh = trigger.dataset.zh === "1";
    const lens = document.createElement("div");
    const tools = document.createElement("div");
    const bitmap = document.createElement("canvas");
    const label = document.createElement("span");
    const hint = document.createElement("strong");
    lens.id = "reader-lens";
    tools.id = "reader-lens-tools";
    lens.hidden = tools.hidden = true;
    bitmap.setAttribute("aria-hidden", "true");
    label.setAttribute("role", "status");
    lens.append(bitmap, label);
    const button = (name, symbol, title) => {
        const b = document.createElement("button");
        b.type = "button";
        b.dataset.action = name;
        b.textContent = symbol;
        b.setAttribute("aria-label", title);
        return b;
    };
    const less = button("out", "−", zh ? "縮小" : "Zoom out");
    const more = button("in", "+", zh ? "放大" : "Zoom in");
    const exit = button("close", "×", zh ? "關閉放大鏡" : "Close magnifier");
    tools.append(less, hint, more, exit);
    document.body.append(lens, tools);
    let source, press, timer, frame, x, y;
    let factor = 2;
    let temporary = false;

    function draw() {
        frame = null;
        const rect = source.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const width = lens.clientWidth, height = lens.clientHeight;
        lens.style.left = Math.max(0, Math.min(innerWidth - width, x - (width / 2))) + "px";
        // Lift the magnified detail clear of the fingertip.
        const offset = height * (press?.pointerType === "touch" ? 0.75 : 0.5);
        lens.style.top = Math.max(0, Math.min(innerHeight - height, y - offset)) + "px";
        const ctx = bitmap.getContext("2d");
        const sx = (factor * bitmap.width) / width;
        const sy = (factor * bitmap.height) / height;
        const dx = (x - rect.left) * sx;
        const dy = (y - rect.top) * sy;
        ctx.clearRect(0, 0, bitmap.width, bitmap.height);
        ctx.drawImage(source, (bitmap.width / 2) - dx, (bitmap.height / 2) - dy,
            sx * rect.width, sy * rect.height);
    }

    function update() {
        label.textContent = (factor * 100) + "%";
        less.disabled = factor <= 1.5;
        more.disabled = factor >= 4;
        draw();
    }

    function stopScroll(event) {
        if (event.cancelable && event.touches.length === 1) event.preventDefault();
    }

    function close() {
        clearTimeout(timer);
        press = null;
        if (lens.hidden) return;
        cancelAnimationFrame(frame);
        frame = source = null;
        surface.removeEventListener("touchmove", stopScroll);
        if (tools.contains(document.activeElement)) trigger.focus({preventScroll: true});
        lens.hidden = tools.hidden = true;
        bitmap.width = bitmap.height = 0;
        trigger.setAttribute("aria-pressed", "false");
    }

    function open(page, px, py, held) {
        if (!page.isConnected || blocked() || window.visualViewport?.scale > 1) return;
        source = page;
        x = px;
        y = py;
        temporary = held;
        if (held) consume();
        lens.hidden = tools.hidden = false;
        less.hidden = more.hidden = exit.hidden = held;
        hint.textContent = held ? (zh ? "放開還原" : "Release to restore") : (zh ? "拖曳移動" : "Drag to move");
        // Bound even a 4K lens to at most 9 MiB of RGBA storage.
        const dpr = Math.min(window.devicePixelRatio, 1536 / Math.max(lens.clientWidth, lens.clientHeight));
        bitmap.width = Math.round(lens.clientWidth * dpr);
        bitmap.height = Math.round(lens.clientHeight * dpr);
        if (!bitmap.getContext("2d")) return close();
        trigger.setAttribute("aria-pressed", "true");
        surface.addEventListener("touchmove", stopScroll, {passive: false});
        if (!held) exit.focus({preventScroll: true});
        toggleReaderControls(false);
        update();
    }

    function toggle() {
        if (!lens.hidden) return close();
        const box = surface.getBoundingClientRect();
        const px = box.left + (surface.clientWidth / 2);
        const py = box.top + (surface.clientHeight / 2);
        // A spread may have a gutter at the exact centre.
        const page = document.elementFromPoint(px, py)?.closest("#mainContent > canvas") ||
            pageSlots[currentImage];
        if (!page) return;
        const rect = page.getBoundingClientRect();
        open(page, (Math.max(rect.left, box.left) + Math.min(rect.right, box.right)) / 2,
            (Math.max(rect.top, box.top) + Math.min(rect.bottom, box.bottom)) / 2, false);
    }

    tools.addEventListener("click", (event) => {
        if (event.target === exit) return close();
        if (event.target !== less && event.target !== more) return;
        factor += event.target === less ? -0.5 : 0.5;
        update();
    });
    window.addEventListener("pointerdown", (event) => {
        if (!event.isPrimary || event.button !== 0 || event.ctrlKey || event.metaKey) return close();
        if (tools.contains(event.target) || trigger.contains(event.target)) return;
        if (!surface.contains(event.target)) return close();
        if (lens.hidden && (!window.readerControls?.lensEnabled() ||
            event.target.tagName !== "CANVAS" || blocked() || window.visualViewport?.scale > 1)) return;
        press = event;
        if (lens.hidden) {
            timer = setTimeout(() => open(event.target, event.clientX, event.clientY, true), 380);
        } else {
            consume();
        }
    }, true);
    window.addEventListener("pointermove", (event) => {
        if (event.pointerId !== press?.pointerId) return;
        if (lens.hidden) {
            if (Math.hypot(event.clientX - press.clientX, event.clientY - press.clientY) > 10) close();
            return;
        }
        const page = document.elementFromPoint(event.clientX, event.clientY)?.closest("#mainContent > canvas");
        if (!page) return;
        source = page;
        x = event.clientX;
        y = event.clientY;
        if (!frame) frame = requestAnimationFrame(draw);
    }, true);
    window.addEventListener("pointerup", (event) => {
        if (event.pointerId !== press?.pointerId) return;
        if (temporary || lens.hidden) close();
        else press = null;
    }, true);
    surface.addEventListener("contextmenu", (event) => {
        if (!lens.hidden || (press && press.pointerType !== "mouse")) event.preventDefault();
    });
    for (const name of ["pointercancel", "blur", "resize", "pagehide"]) window.addEventListener(name, close);
    document.addEventListener("visibilitychange", close);
    surface.addEventListener("scroll", close, {passive: true});
    return {toggle, close, active: () => !lens.hidden};
}
