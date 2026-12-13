#!/usr/bin/env python3
"""Probe Calibre-Web comic reader performance through headless Chrome.

Live mode uses only the Python standard library. Run with --isolated --help
for local measurements with a disposable reader and no real account.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass


DEFAULT_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


class CdpError(RuntimeError):
    pass


def wait_for_json(url: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - keep startup diagnostics simple
            last_error = exc
            time.sleep(0.1)
    raise CdpError(f"Timed out waiting for {url}: {last_error}")


def request_json(url: str, method: str = "GET") -> dict:
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def read_http_headers(sock: socket.socket) -> bytes:
    data = bytearray()
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data.extend(chunk)
    return bytes(data)


class WebSocket:
    def __init__(self, ws_url: str) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws":
            raise CdpError(f"Only ws:// URLs are supported: {ws_url}")
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 80
        self.path = parsed.path
        if parsed.query:
            self.path += "?" + parsed.query
        self.sock = socket.create_connection((self.host, self.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        headers = read_http_headers(self.sock)
        if b" 101 " not in headers.split(b"\r\n", 1)[0]:
            raise CdpError(f"WebSocket upgrade failed: {headers[:200]!r}")

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        frame = bytearray([0x81])
        length = len(payload)
        if length < 126:
            frame.append(0x80 | length)
        elif length < 65536:
            frame.append(0x80 | 126)
            frame.extend(struct.pack("!H", length))
        else:
            frame.append(0x80 | 127)
            frame.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        frame.extend(mask)
        frame.extend(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(frame)

    def recv_text(self) -> str:
        while True:
            first = self.sock.recv(2)
            if len(first) < 2:
                raise CdpError("WebSocket closed")
            opcode = first[0] & 0x0F
            masked = bool(first[1] & 0x80)
            length = first[1] & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = bytearray(self._recv_exact(length))
            if masked:
                for index in range(length):
                    payload[index] ^= mask[index % 4]
            if opcode == 0x8:
                raise CdpError("WebSocket close frame received")
            if opcode == 0x9:
                continue
            if opcode in (0x1, 0x0):
                return payload.decode("utf-8")

    def _recv_exact(self, length: int) -> bytes:
        data = bytearray()
        while len(data) < length:
            chunk = self.sock.recv(length - len(data))
            if not chunk:
                raise CdpError("WebSocket closed while reading frame")
            data.extend(chunk)
        return bytes(data)

    def close(self) -> None:
        self.sock.close()


@dataclass
class NetworkSummary:
    archive_requests: int = 0
    archive_bytes: int = 0
    archive_206: int = 0
    archive_200: int = 0
    archive_failures: int = 0


class CdpClient:
    def __init__(self, ws_url: str) -> None:
        self.ws = WebSocket(ws_url)
        self.next_id = 0
        self.events: list[dict] = []

    def call(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        self.next_id += 1
        message_id = self.next_id
        self.ws.send_text(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            message = json.loads(self.ws.recv_text())
            if message.get("id") == message_id:
                if "error" in message:
                    raise CdpError(f"{method} failed: {message['error']}")
                return message.get("result", {})
            self.events.append(message)
        raise CdpError(f"Timed out waiting for {method}")

    def drain_events(self, seconds: float, archive_url: str) -> tuple[list[str], NetworkSummary]:
        deadline = time.time() + seconds
        console_errors: list[str] = []
        network = NetworkSummary()
        request_urls: dict[str, str] = {}
        self.ws.sock.settimeout(0.5)
        while time.time() < deadline:
            try:
                raw = self.ws.recv_text()
            except socket.timeout:
                continue
            message = json.loads(raw)
            method = message.get("method")
            params = message.get("params", {})
            if method == "Runtime.consoleAPICalled":
                if params.get("type") in {"error", "warning"}:
                    args = params.get("args", [])
                    rendered = " ".join(str(arg.get("value", arg.get("description", ""))) for arg in args)
                    console_errors.append(f"{params.get('type')}: {rendered}".strip())
            elif method == "Log.entryAdded":
                entry = params.get("entry", {})
                if entry.get("level") in {"error", "warning"}:
                    console_errors.append(f"{entry.get('level')}: {entry.get('text', '')}")
            elif method == "Network.requestWillBeSent":
                request_id = params.get("requestId", "")
                request_url = params.get("request", {}).get("url", "")
                request_urls[request_id] = request_url
                if request_url.startswith(archive_url):
                    network.archive_requests += 1
            elif method == "Network.responseReceived":
                request_id = params.get("requestId", "")
                if request_urls.get(request_id, "").startswith(archive_url):
                    status = int(params.get("response", {}).get("status", 0))
                    if status == 206:
                        network.archive_206 += 1
                    elif status == 200:
                        network.archive_200 += 1
            elif method == "Network.loadingFinished":
                request_id = params.get("requestId", "")
                if request_urls.get(request_id, "").startswith(archive_url):
                    network.archive_bytes += int(params.get("encodedDataLength", 0))
            elif method == "Network.loadingFailed":
                request_id = params.get("requestId", "")
                if request_urls.get(request_id, "").startswith(archive_url):
                    network.archive_failures += 1
        self.ws.sock.settimeout(None)
        return console_errors, network

    def close(self) -> None:
        self.ws.close()


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def runtime_eval(client: CdpClient, expression: str, timeout: float = 10.0) -> dict:
    return client.call(
        "Runtime.evaluate",
        {
            "expression": expression,
            "awaitPromise": True,
            "returnByValue": True,
            "timeout": int(timeout * 1000),
        },
        timeout=timeout + 2,
    )


def chrome_memory_tree(root_pid: int) -> dict:
    try:
        raw = subprocess.check_output(["ps", "-axo", "pid=,ppid=,rss=,comm="], text=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        return {"error": str(exc)}

    rows: list[tuple[int, int, int, str]] = []
    children: dict[int, list[int]] = {}
    for line in raw.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) != 4:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            rss_kib = int(parts[2])
        except ValueError:
            continue
        command = parts[3]
        rows.append((pid, ppid, rss_kib, command))
        children.setdefault(ppid, []).append(pid)

    descendants: set[int] = set()
    stack = [root_pid]
    while stack:
        pid = stack.pop()
        if pid in descendants:
            continue
        descendants.add(pid)
        stack.extend(children.get(pid, []))

    processes = [
        {"pid": pid, "ppid": ppid, "rss_kib": rss_kib, "command": command}
        for pid, ppid, rss_kib, command in rows
        if pid in descendants
    ]
    return {
        "process_count": len(processes),
        "total_rss_kib": sum(item["rss_kib"] for item in processes),
        "largest": sorted(processes, key=lambda item: item["rss_kib"], reverse=True)[:8],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--isolated", action="store_true", help="Run a local test reader without a Calibre library.")
    live = "--isolated" not in sys.argv[1:]
    if not live:
        if __package__:
            from .reader_benchmark import add_options, benchmark
        else:
            from reader_benchmark import add_options, benchmark
        add_options(parser)
    parser.add_argument("--base-url", required=live)
    parser.add_argument("--book-id", required=live, help="Book id or comma-separated book ids.")
    parser.add_argument("--username", required=live)
    parser.add_argument("--password", required=live)
    parser.add_argument("--chrome", default=DEFAULT_CHROME)
    parser.add_argument("--observe-seconds", type=float, default=45.0)
    parser.add_argument("--jump-pages", default="120,240")
    parser.add_argument("--viewport", default="", help="Viewport as WIDTHxHEIGHT, for example 1920x1080.")
    parser.add_argument("--device-scale-factor", type=float, default=0.0)
    parser.add_argument("--auto-close-check", action="store_true", help="Verify autoClose triggers at the end of the reader.")
    parser.add_argument("--keep-profile", action="store_true")
    parser.add_argument(
        "--allow-read-status",
        action="store_true",
        help="Allow jump tests to trigger the reader's read-status POST when landing on the last page.",
    )
    args = parser.parse_args()
    if args.isolated and any((args.base_url, args.book_id, args.username, args.password)):
        parser.error("Do not pass a live URL, book or credentials to --isolated")
    book_ids = [] if args.isolated else [item.strip() for item in str(args.book_id).split(",") if item.strip()]
    if len(book_ids) > 1:
        results = []
        for book_id in book_ids:
            cmd = [
                sys.executable,
                __file__,
                "--base-url",
                args.base_url,
                "--book-id",
                book_id,
                "--username",
                args.username,
                "--password",
                args.password,
                "--chrome",
                args.chrome,
                "--observe-seconds",
                str(args.observe_seconds),
                "--jump-pages",
                args.jump_pages,
            ]
            if args.viewport:
                cmd.extend(["--viewport", args.viewport])
            if args.device_scale_factor:
                cmd.extend(["--device-scale-factor", str(args.device_scale_factor)])
            if args.auto_close_check:
                cmd.append("--auto-close-check")
            if args.allow_read_status:
                cmd.append("--allow-read-status")
            last_exc: subprocess.CalledProcessError | None = None
            for attempt in range(3):
                try:
                    raw = subprocess.check_output(cmd, text=True)
                    break
                except subprocess.CalledProcessError as exc:
                    last_exc = exc
                    if attempt == 2:
                        raise
                    time.sleep(2.0 * (attempt + 1))
            else:
                raise last_exc or RuntimeError("unreachable multi-book probe retry failure")
            results.append(json.loads(raw))
        classifications: dict[str, int] = {}
        for result in results:
            label = result.get("metrics", {}).get("visibleCanvasColor", {}).get("classification", "unknown")
            classifications[label] = classifications.get(label, 0) + 1
        print(json.dumps({"book_results": results, "classification_summary": classifications}, ensure_ascii=False, indent=2))
        return 0
    try:
        book_id = None if args.isolated else int(book_ids[0])
    except (IndexError, ValueError) as exc:
        raise SystemExit(f"--book-id must be an integer or comma-separated integers: {args.book_id}") from exc

    port = find_free_port()
    profile_dir = tempfile.mkdtemp(prefix="calibre-chrome-profile-")
    chrome_cmd = [
        args.chrome,
        "--headless=new",
        "--disable-gpu",
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--disable-extensions",
        "about:blank",
    ]
    chrome_stderr_path = os.path.join(profile_dir, "chrome-stderr.log")
    chrome_stderr = open(chrome_stderr_path, "w", encoding="utf-8")
    chrome = subprocess.Popen(chrome_cmd, stdout=subprocess.DEVNULL, stderr=chrome_stderr)
    client: CdpClient | None = None
    try:
        try:
            wait_for_json(f"http://127.0.0.1:{port}/json/version")
        except CdpError as exc:
            chrome.poll()
            chrome_stderr.flush()
            try:
                with open(chrome_stderr_path, "r", encoding="utf-8", errors="replace") as err_file:
                    stderr_tail = err_file.read()[-2000:]
            except OSError:
                stderr_tail = ""
            raise CdpError(
                f"{exc}; chrome_returncode={chrome.returncode}; chrome_stderr_tail={stderr_tail!r}"
            ) from exc
        target = request_json(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT")
        client = CdpClient(target["webSocketDebuggerUrl"])
        client.call("Page.enable")
        client.call("Runtime.enable")
        client.call("Network.enable")
        client.call("Log.enable")
        client.call("Performance.enable")
        if args.viewport:
            try:
                viewport_w, viewport_h = (int(part) for part in args.viewport.lower().split("x", 1))
                client.call(
                    "Emulation.setDeviceMetricsOverride",
                    {
                        "width": viewport_w,
                        "height": viewport_h,
                        "deviceScaleFactor": args.device_scale_factor or 1,
                        "mobile": False,
                    },
                )
            except ValueError as exc:
                raise CdpError(f"Invalid --viewport {args.viewport!r}; expected WIDTHxHEIGHT") from exc

        if args.isolated:
            ws = request_json(f"http://127.0.0.1:{port}/json/version")["webSocketDebuggerUrl"]
            browser = CdpClient(ws)
            try:
                result = benchmark(args, client, browser, lambda: chrome_memory_tree(chrome.pid))
            finally:
                browser.close()
            print(json.dumps(result, indent=2, allow_nan=False))
            return int(result["failures"] > 0)

        base = args.base_url.rstrip("/")
        reader_url = f"{base}/read/{book_id}/cbz"
        archive_url = f"{base}/show/{book_id}/cbz"
        login_url = f"{base}/login?next={urllib.parse.quote(f'/read/{book_id}/cbz')}"

        start = time.time()
        client.call("Page.navigate", {"url": login_url})
        time.sleep(1.0)
        runtime_eval(
            client,
            """
            (() => {
              document.querySelector('[name="username"]').value = %r;
              document.querySelector('[name="password"]').value = %r;
              document.querySelector('form').requestSubmit();
              return true;
            })()
            """
            % (args.username, args.password),
        )
        time.sleep(2.0)
        client.call("Page.navigate", {"url": reader_url})

        console_errors, network = client.drain_events(args.observe_seconds, archive_url)
        jump_results = []
        jump_pages = [
            int(item)
            for item in args.jump_pages.split(",")
            if item.strip().isdigit()
        ]
        if jump_pages and not args.allow_read_status:
            runtime_eval(
                client,
                """
                (() => {
                  window.__kthoomProbeSuppressedReadStatus = 0;
                  if (typeof window.setRead === 'function' && !window.__kthoomProbeOriginalSetRead) {
                    window.__kthoomProbeOriginalSetRead = window.setRead;
                    window.setRead = function() {
                      window.__kthoomProbeSuppressedReadStatus += 1;
                    };
                  }
                  return true;
                })()
                """,
            )
        for page in jump_pages:
            runtime_eval(
                client,
                """
                (() => {
                  const total = Array.isArray(window.imageFiles) ? window.imageFiles.length : 0;
                  window.currentImage = Math.max(0, Math.min(total - 1, %d - 1));
                  if (typeof window.updatePage === 'function') window.updatePage();
                  return window.currentImage + 1;
                })()
                """
                % page,
            )
            jump_errors, jump_network = client.drain_events(8.0, archive_url)
            console_errors.extend(jump_errors)
            jump_metrics = runtime_eval(
                client,
                """
                (() => {
                  const canvases = Array.from(document.querySelectorAll('canvas'));
                  const index = window.currentImage || 0;
                  const canvas = canvases[index] || null;
                  const images = Array.isArray(window.imageFiles) ? window.imageFiles : [];
                  return {
                    requestedPage: %d,
                    currentPage: index + 1,
                    pageLabel: document.querySelector('.page') ? document.querySelector('.page').textContent : '',
                    loadedImageFiles: images.filter(Boolean).length,
                    canvasWidth: canvas ? canvas.width : null,
                    canvasHeight: canvas ? canvas.height : null,
                    canvasVisible: canvas ? (canvas.offsetWidth > 0 && canvas.offsetHeight > 0) : false,
                    suppressedReadStatusPosts: window.__kthoomProbeSuppressedReadStatus || 0,
                    bodyTextStart: document.body.innerText.slice(0, 200)
                  };
                })()
                """
                % page,
            )
            jump_results.append(
                {
                    "page": page,
                    "network": jump_network.__dict__,
                    "metrics": jump_metrics.get("result", {}).get("value", {}),
                }
            )
        auto_close_result = None
        if args.auto_close_check:
            auto_close_result = runtime_eval(
                client,
                """
                (() => {
                  const total = Array.isArray(window.imageFiles) ? window.imageFiles.length : 0;
                  window.__kthoomProbeCloseCalled = false;
                  window.close = function() { window.__kthoomProbeCloseCalled = true; };
                  window.settings.pageDisplay = 2;
                  window.settings.autoClose = 1;
                  window.currentImage = Math.max(0, total - 1);
                  if (typeof window.pageDisplayUpdate === 'function') window.pageDisplayUpdate();
                  if (typeof window.showNextPage === 'function') window.showNextPage();
                  return {
                    totalImages: total,
                    currentImage: window.currentImage,
                    closeCalled: !!window.__kthoomProbeCloseCalled,
                    pageDisplay: window.settings.pageDisplay,
                    autoClose: window.settings.autoClose
                  };
                })()
                """,
            ).get("result", {}).get("value", {})
        metrics = runtime_eval(
            client,
            """
            (() => {
              function colorStats(canvas) {
                if (!canvas || !canvas.width || !canvas.height) return null;
                const ctx = canvas.getContext('2d', {willReadFrequently: true}) || canvas.getContext('2d');
                const w = canvas.width;
                const h = canvas.height;
                const stepX = Math.max(1, Math.floor(w / 96));
                const stepY = Math.max(1, Math.floor(h / 96));
                let samples = 0;
                let saturationSum = 0;
                let channelDiffSum = 0;
                for (let y = 0; y < h; y += stepY) {
                  const row = ctx.getImageData(0, y, w, 1).data;
                  for (let x = 0; x < w; x += stepX) {
                    const offset = x * 4;
                    const r = row[offset], g = row[offset + 1], b = row[offset + 2];
                    const maxc = Math.max(r, g, b);
                    const minc = Math.min(r, g, b);
                    saturationSum += maxc > 0 ? (maxc - minc) / maxc : 0;
                    channelDiffSum += (Math.abs(r - g) + Math.abs(g - b) + Math.abs(r - b)) / (3 * 255);
                    samples += 1;
                  }
                }
                const avgSaturation = samples ? saturationSum / samples : 0;
                const avgChannelDiff = samples ? channelDiffSum / samples : 0;
                const colorThresholds = {avgSaturation: 0.24, avgChannelDiff: 0.115};
                const classification = (
                  avgSaturation > colorThresholds.avgSaturation ||
                  avgChannelDiff > colorThresholds.avgChannelDiff
                ) ? 'color' : 'grayscale';
                return {samples, avgSaturation, avgChannelDiff, colorThresholds, classification};
              }
              const nav = performance.getEntriesByType('navigation')[0];
              const resources = performance.getEntriesByType('resource')
                .filter((entry) => entry.name.includes('/show/'));
              const canvases = Array.from(document.querySelectorAll('canvas'));
              const images = Array.isArray(window.imageFiles) ? window.imageFiles : [];
              const thumbs = Array.isArray(window.thumbnailReady) ? window.thumbnailReady : [];
              const visible = canvases.filter((canvas) => canvas.offsetWidth > 0 && canvas.offsetHeight > 0);
              const renderStats = window.__kthoomRenderStats || {};
              return {
                href: location.href,
                title: document.title,
                readyState: document.readyState,
                viewport: {
                  width: window.innerWidth,
                  height: window.innerHeight,
                  devicePixelRatio: window.devicePixelRatio || 1
                },
                elapsedMs: Math.round(performance.now()),
                navDuration: nav ? Math.round(nav.duration) : null,
                resourceCount: resources.length,
                resourceTransferSize: Math.round(resources.reduce((sum, entry) => sum + (entry.transferSize || 0), 0)),
                canvasCount: canvases.length,
                visibleCanvasCount: visible.length,
                visibleCanvasColor: colorStats(visible[0]),
                visibleCanvasMetrics: visible.slice(0, 4).map((canvas) => {
                  const rect = canvas.getBoundingClientRect();
                  const style = getComputedStyle(canvas);
                  return {
                    width: canvas.width,
                    height: canvas.height,
                    rectWidth: rect.width,
                    rectHeight: rect.height,
                    styleWidth: style.width,
                    styleHeight: style.height,
                    render: canvas.__kthoomRender || null
                  };
                }),
                imageFilesLength: images.length,
                loadedImageFiles: images.filter(Boolean).length,
                thumbnailReadyLength: thumbs.length,
                readyThumbnails: thumbs.filter(Boolean).length,
                renderStats: renderStats,
                suppressedReadStatusPosts: window.__kthoomProbeSuppressedReadStatus || 0,
                bodyTextStart: document.body.innerText.slice(0, 500)
              };
            })()
            """,
        )
        value = metrics.get("result", {}).get("value", {})
        performance_metrics = client.call("Performance.getMetrics").get("metrics", [])
        perf = {item.get("name"): item.get("value") for item in performance_metrics}
        dom_counters = client.call("Memory.getDOMCounters")
        process_memory = chrome_memory_tree(chrome.pid)
        result = {
            "profile_dir": profile_dir,
            "book_id": book_id,
            "reader_url": reader_url,
            "elapsed_wall_ms": int((time.time() - start) * 1000),
            "network": network.__dict__,
            "console_errors": console_errors[:30],
            "jump_results": jump_results,
            "auto_close_result": auto_close_result,
            "metrics": value,
            "chrome_metrics": {
                "JSHeapUsedSize": perf.get("JSHeapUsedSize"),
                "JSHeapTotalSize": perf.get("JSHeapTotalSize"),
                "Nodes": perf.get("Nodes"),
                "Documents": perf.get("Documents"),
                "Frames": perf.get("Frames"),
                "LayoutCount": perf.get("LayoutCount"),
                "RecalcStyleCount": perf.get("RecalcStyleCount"),
            },
            "dom_counters": dom_counters,
            "process_memory": process_memory,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        if client is not None:
            client.close()
        chrome.terminate()
        chrome_stderr.close()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.kill()
        if not args.keep_profile:
            shutil.rmtree(profile_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
