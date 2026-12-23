/* eslint-env es6 */
(function () {
    "use strict";

    const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

    function mount({kind, button, steps, onStep, onClose, invite}) {
        const dialog = document.getElementById("operation-tour");
        const active = () => !!dialog && dialog.open;
        if (!dialog || !button || !dialog.showModal || dialog.dataset.kind !== kind) return {active};
        const find = (s) => dialog.querySelector(s);
        const card = find(".ot-card");
        const spot = find(".ot-spot");
        const zones = find(".ot-zones");
        const title = find("#tour-title");
        const examples = dialog.querySelectorAll("[data-tour-example]");
        const back = find("[data-tour-back]");
        const next = find("[data-tour-next]");
        const skip = find("[data-tour-skip]");
        const device = window.calibreDeviceType === "phone" ? "touch" : window.calibreDeviceType;
        const t = (tw, en) => dialog.dataset.zh === "1" ? tw : en;
        let index = 0;
        let frame;
        let items;
        let pending = dialog.dataset[device] === "1";

        function position() {
            if (!active()) return;
            const item = items[index];
            const w = dialog.clientWidth;
            const h = dialog.clientHeight;
            // Keep the pointer outside the card unless enlarged text needs scrolling.
            card.style.maxHeight = (h - 20) + "px";
            card.style.overflow = card.offsetHeight >= h - 20 ? "auto" : "visible";
            const width = card.offsetWidth;
            const height = card.offsetHeight;
            if (kind === "advanced") {
                const block = h < 2 * (height + 60) ? "start" : "center";
                item.target.scrollIntoView({block, inline: "nearest", behavior: "instant"});
            }
            const rect = item.target.getBoundingClientRect();
            let left = Math.max(4, rect.left - 5);
            let right = Math.min(w - 4, rect.right + 5);
            let top = Math.max(4, rect.top - 5);
            let bottom = Math.min(h - 4, rect.bottom + 5);
            if (item.zones) {
                const zoneHeight = clamp(h * 0.19, 68, 160);
                const half = zoneHeight / 2;
                const mid = Math.max(half + 6, Math.min(h * 0.37, h - height - half - 44));
                top = mid - half;
                bottom = top + zoneHeight;
                left = rect.left + (rect.width * 0.35);
                right = rect.right - (rect.width * 0.35);
                Object.assign(zones.style, {left: rect.left + "px", width: rect.width + "px",
                    top: top + "px", height: zoneHeight + "px"});
            }
            // Match the desktop navigation breakpoint. Touch layouts follow the current viewport orientation.
            const preferSide = device === "desktop" ? w >= 768 : w > h;
            const fitsVertical = bottom + height + 30 <= h || top >= height + 30;
            const trySide = !item.zones && (preferSide || !fitsVertical);
            const onRight = trySide && right + width + 40 <= w;
            const onLeft = trySide && !onRight && left >= width + 40;
            const beside = onRight || onLeft;
            // A large cover can fill a short viewport. Highlight just its visible portion.
            if (!beside && !fitsVertical && !item.zones) {
                if (top + bottom > h) top = Math.max(top, height + 30);
                else bottom = Math.min(bottom, h - height - 30);
            }
            const midX = (left + right) / 2;
            const midY = (top + bottom) / 2;
            let x = clamp(midX - (width / 2), 10, w - width - 10);
            let y = bottom + 19;
            let side = "below";
            if (beside) {
                side = onLeft ? "left" : "right";
                x = onLeft ? left - width - 20 : right + 20;
                y = clamp(midY - (height / 2), 10, h - height - 10);
            } else if (y + height > h - 8) {
                side = "above";
                y = top - height - 19;
            }
            const visible = right > left && bottom > top && rect.width > 0;
            if (!visible || y < 5) {
                side = "fixed";
                y = h - height - 8;
            }
            const point = beside ? clamp(midY - y, 20, height - 20) : clamp(midX - x, 20, width - 20);
            card.dataset.side = side;
            card.style.setProperty("--point", point + "px");
            Object.assign(card.style, {left: x + "px", top: y + "px"});
            Object.assign(spot.style, {left: left + "px", top: top + "px",
                width: (visible ? right - left : 0) + "px", height: (visible ? bottom - top : 0) + "px"});
        }

        function schedule() {
            cancelAnimationFrame(frame);
            frame = requestAnimationFrame(position);
        }

        const observer = new ResizeObserver(schedule);
        function visit(i) {
            index = i;
            const item = items[i];
            card.dataset.step = String(i + 1);
            const last = i === items.length - 1;
            if (onStep) onStep(i);
            if (kind === "home") {
                item.target.scrollIntoView({block: "nearest", inline: "nearest", behavior: "instant"});
                const nav = document.getElementById("library-nav");
                if (nav && !nav.contains(item.target) && item.target.getBoundingClientRect().top < nav.getBoundingClientRect().bottom) {
                    item.target.scrollIntoView({block: "center", inline: "nearest", behavior: "instant"});
                }
            }
            title.textContent = item.title;
            examples.forEach((example) => {
                example.hidden = example.dataset.tourExample !== item.example;
            });
            find("#tour-text").textContent = item.text;
            find(".ot-count").textContent = (i + 1) + " / " + items.length;
            find(".ot-dots").replaceChildren(...items.map((_, n) => {
                const dot = document.createElement("i");
                dot.classList.toggle("current", i === n);
                return dot;
            }));
            if (zones) {
                zones.hidden = !item.zones;
                const labels = [t("上一頁", "Previous"), t("下一頁", "Next")];
                zones.querySelectorAll("span").forEach((el, n) => {
                    el.previousElementSibling.textContent = (item.vertical ? ["↑", "↓"] : ["‹", "›"])[n];
                    el.textContent = labels[item.rtl ? 1 - n : n];
                });
            }
            back.hidden = !i;
            skip.textContent = last ? t("關閉", "Close") : t("略過", "Skip");
            next.textContent = last ? (kind === "reader" ? t("開始閱讀", "Read") : t("完成導覽", "Finish")) : t("下一步 ›", "Next ›");
            card.scrollTop = 0;
            observer.disconnect();
            observer.observe(card);
            observer.observe(item.target);
            position();
            schedule();
            title.focus({preventScroll: true});
        }

        function hideInvite() {
            invite.element.hidden = true;
            button.focus({preventScroll: true});
        }

        function start() {
            if (active() || !button.isConnected) return;
            items = steps();
            if (!items.length) return;
            if (invite) hideInvite();
            dialog.showModal();
            window.addEventListener("resize", schedule);
            visit(0);
        }

        function finish() {
            if (!active()) return;
            observer.disconnect();
            cancelAnimationFrame(frame);
            window.removeEventListener("resize", schedule);
            dialog.close();
            if (onClose) onClose();
            acknowledge();
        }

        function acknowledge() {
            if (!pending) return;
            pending = false;
            // A failed save can retry on replay.
            fetch(dialog.dataset.url, {
                method: "POST", keepalive: true,
                headers: {"Content-Type": "application/json", "X-CSRFToken": dialog.dataset.csrf},
                body: JSON.stringify({kind, device})
            }).then((response) => response.json()).then((result) => {
                pending = !result.ok;
            }).catch(() => {
                pending = true;
            });
        }

        button.hidden = false;
        button.addEventListener("click", start);
        skip.onclick = finish;
        back.onclick = () => visit(index - 1);
        next.onclick = () => index + 1 < items.length ? visit(index + 1) : finish();
        if (zones) find("[data-tour-center]").onclick = () => next.click();
        dialog.oncancel = (event) => {
            event.preventDefault();
            finish();
        };
        dialog.onkeydown = (event) => {
            event.stopPropagation();
            if (event.key === "ArrowLeft" && index) back.click();
            if (event.key === "ArrowRight") next.click();
        };
        if (invite) {
            invite.element.hidden = !pending;
            invite.start.onclick = start;
            invite.dismiss.onclick = () => {
                hideInvite();
                acknowledge();
            };
        } else if (pending) {
            requestAnimationFrame(() => {
                if (pending && !document.querySelector("dialog[open]")) start();
            });
        }
        return {active};
    }

    window.CalibreTour = {mount};
}());
