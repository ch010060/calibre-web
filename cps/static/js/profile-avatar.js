/* Crop locally. Only the square JPEG is posted, independently of profile edits. */
(function () {
    "use strict";
    const root = document.getElementById("profile-avatar");
    if (!root) return;
    const file = root.querySelector("#avatar-file");
    const choose = root.querySelector("#avatar-choose");
    const reset = root.querySelector("#avatar-reset");
    const status = root.querySelector("#avatar-status");
    const dialog = root.querySelector("dialog");
    const crop = root.querySelector("#avatar-crop");
    const canvas = crop.querySelector("canvas");
    const zoom = crop.querySelector("input");
    const cancel = dialog.querySelector("#avatar-cancel");
    const save = dialog.querySelector("#avatar-save");
    const feedback = dialog.querySelector("#avatar-feedback");
    let source;
    let drag;
    let x, y;

    // Position in source pixels so zoom preserves the point under the center.
    function side() {
        return Math.min(source.naturalWidth, source.naturalHeight) * 100 / zoom.valueAsNumber;
    }

    function render() {
        const size = side();
        const half = size / 2;
        x = Math.max(half, Math.min(source.naturalWidth - half, x));
        y = Math.max(half, Math.min(source.naturalHeight - half, y));
        const ctx = canvas.getContext("2d");
        ctx.fillStyle = "#232429";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        // The public JPEG must not expose anything outside the circular preview.
        const radius = canvas.width / 2;
        ctx.save();
        ctx.beginPath();
        ctx.arc(radius, radius, radius, 0, 2 * Math.PI);
        ctx.clip();
        ctx.drawImage(source, x - half, y - half, size, size, 0, 0, canvas.width, canvas.height);
        ctx.restore();
    }

    function openEditor(image) {
        source = image;
        crop.hidden = !image;
        root.querySelector("#avatar-confirm").hidden = !!image;
        feedback.textContent = "";
        status.textContent = "";
        if (image) {
            x = image.naturalWidth / 2;
            y = image.naturalHeight / 2;
            zoom.value = 100;
            render();
        }
        dialog.showModal();
    }

    choose.addEventListener("click", () => file.click());
    file.addEventListener("change", async () => {
        const image = file.files[0];
        file.value = "";
        if (!image) return;
        if (!["image/jpeg", "image/png", "image/webp"].includes(image.type) || image.size > 10000000) {
            status.textContent = root.dataset.invalid;
            return;
        }
        choose.disabled = reset.disabled = true;
        try {
            const decoded = new Image();
            // The profile's image policy allows data URLs, not blob URLs.
            decoded.src = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(reader.result);
                reader.onerror = reader.onabort = reject;
                reader.readAsDataURL(image);
            });
            await decoded.decode();
            if (decoded.naturalWidth * decoded.naturalHeight > 25000000) {
                status.textContent = root.dataset.invalid;
                return;
            }
            openEditor(decoded);
        } catch {
            status.textContent = root.dataset.invalid;
        } finally {
            choose.disabled = reset.disabled = false;
        }
    });

    zoom.addEventListener("input", render);
    canvas.addEventListener("keydown", (event) => {
        const direction = {ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1]}[event.key];
        if (!direction || save.disabled) return;
        event.preventDefault();
        x += direction[0] * side() / 32;
        y += direction[1] * side() / 32;
        render();
    });
    canvas.addEventListener("pointerdown", (event) => {
        if (event.button !== 0 || !event.isPrimary || save.disabled) return;
        canvas.setPointerCapture(event.pointerId);
        drag = {id: event.pointerId, left: event.clientX, top: event.clientY, x, y};
    });
    canvas.addEventListener("pointermove", (event) => {
        if (!drag || drag.id !== event.pointerId || save.disabled) return;
        const scale = side() / canvas.getBoundingClientRect().width;
        x = drag.x - ((event.clientX - drag.left) * scale);
        y = drag.y - ((event.clientY - drag.top) * scale);
        render();
    });
    canvas.addEventListener("pointerup", (event) => {
        if (!drag || drag.id !== event.pointerId || save.disabled) return;
        if (Math.hypot(event.clientX - drag.left, event.clientY - drag.top) < 4) {
            const rect = canvas.getBoundingClientRect();
            const scale = side() / rect.width;
            x = drag.x + ((event.clientX - rect.left - (rect.width / 2)) * scale);
            y = drag.y + ((event.clientY - rect.top - (rect.height / 2)) * scale);
            render();
        }
        drag = null;
    });
    canvas.addEventListener("lostpointercapture", () => {
        drag = null;
    });
    reset.addEventListener("click", () => openEditor(null));
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", (event) => {
        if (save.disabled) event.preventDefault();
    });
    dialog.addEventListener("close", () => {
        source = drag = null;
        choose.focus({preventScroll: true});
    });

    function updatePictures(url) {
        const account = document.getElementById("account-avatar");
        const preview = root.querySelector(".avatar-preview img");
        for (const image of [preview, account, document.getElementById("mobile-account-avatar")]) {
            if (!image) continue;
            if (image === preview) image.hidden = !url;
            else image.classList.toggle("hidden", !url);
            if (url) image.src = url;
            else image.removeAttribute("src");
        }
        if (account && account.parentElement.id === "top_user") {
            account.parentElement.querySelector(".glyphicon-user").classList.toggle("hidden", !!url);
        }
        reset.hidden = !url;
    }

    save.addEventListener("click", async () => {
        save.disabled = cancel.disabled = zoom.disabled = true;
        feedback.textContent = root.dataset.saving;
        const request = new AbortController();
        const timeout = window.setTimeout(() => request.abort(), 15000);
        try {
            const data = new FormData();
            data.append("csrf_token", root.dataset.csrf);
            if (source) {
                const jpeg = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
                data.append("avatar", jpeg, "avatar.jpg");
            } else {
                data.append("reset", "1");
            }
            const response = await fetch(root.dataset.url, {method: "POST", body: data, signal: request.signal});
            const result = await response.json();
            if (!response.ok || !("url" in result)) {
                feedback.textContent = result.error || root.dataset.failure;
                return;
            }
            updatePictures(result.url);
            dialog.close();
            status.textContent = root.dataset.saved;
        } catch {
            feedback.textContent = root.dataset.failure;
        } finally {
            window.clearTimeout(timeout);
            save.disabled = cancel.disabled = zoom.disabled = false;
        }
    });
}());
