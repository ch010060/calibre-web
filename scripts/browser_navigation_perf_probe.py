#!/usr/bin/env python3
"""Measure Calibre-Web navigation timing with headless Chrome.

This intentionally reuses the standard-library CDP helpers from the comic
reader probe, so it adds no project dependency.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse

from browser_cbz_perf_probe import CdpClient, DEFAULT_CHROME, find_free_port, request_json, runtime_eval, wait_for_json


DEFAULT_PATHS = [
    "/",
    "/book/759",
    "/book/8481",
    "/author",
    "/series",
    "/category",
    "/books/author/stored/1",
    "/books/category/stored/1",
    "/books/series/stored/1",
]


def login(client: CdpClient, base_url: str, username: str, password: str) -> None:
    client.call("Page.navigate", {"url": base_url.rstrip("/") + "/login?next=/"})
    wait_for_ready_state(client)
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
        % (username, password),
    )
    wait_for_ready_state(client)


def wait_for_ready_state(client: CdpClient, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = runtime_eval(client, "document.readyState", timeout=1).get("result", {}).get("value")
        if value in {"interactive", "complete"}:
            return
        time.sleep(0.1)
    raise TimeoutError("Timed out waiting for document.readyState")


def collect_navigation(client: CdpClient, url: str, settle_seconds: float) -> dict:
    client.events.clear()
    client.call("Network.clearBrowserCache")
    client.call("Performance.enable")
    start = time.time()
    client.call("Page.navigate", {"url": url})
    wait_for_ready_state(client, timeout=20)
    time.sleep(settle_seconds)
    wall_ms = int((time.time() - start) * 1000)

    metrics = runtime_eval(
        client,
        """
        (() => {
          const nav = performance.getEntriesByType('navigation')[0];
          const resources = performance.getEntriesByType('resource');
          const paints = performance.getEntriesByType('paint');
          const byKind = {};
          for (const entry of resources) {
            const kind = entry.initiatorType || 'other';
            if (!byKind[kind]) byKind[kind] = {
              count: 0,
              transferSize: 0,
              encodedBodySize: 0,
              duration: 0,
              maxDuration: 0
            };
            byKind[kind].count += 1;
            byKind[kind].transferSize += entry.transferSize || 0;
            byKind[kind].encodedBodySize += entry.encodedBodySize || 0;
            byKind[kind].duration += entry.duration || 0;
            byKind[kind].maxDuration = Math.max(byKind[kind].maxDuration, entry.duration || 0);
          }
          const slowResources = resources
            .slice()
            .sort((a, b) => b.duration - a.duration)
            .slice(0, 12)
            .map((entry) => ({
              url: entry.name,
              initiatorType: entry.initiatorType,
              duration: Math.round(entry.duration),
              transferSize: Math.round(entry.transferSize || 0),
              encodedBodySize: Math.round(entry.encodedBodySize || 0)
            }));
          const imgs = Array.from(document.images);
          return {
            href: location.href,
            title: document.title,
            readyState: document.readyState,
            bodyTextStart: document.body.innerText.slice(0, 120),
            nav: nav ? {
              duration: Math.round(nav.duration),
              redirect: Math.round(nav.redirectEnd - nav.redirectStart),
              dns: Math.round(nav.domainLookupEnd - nav.domainLookupStart),
              connect: Math.round(nav.connectEnd - nav.connectStart),
              request: Math.round(nav.responseStart - nav.requestStart),
              response: Math.round(nav.responseEnd - nav.responseStart),
              domInteractive: Math.round(nav.domInteractive),
              domContentLoaded: Math.round(nav.domContentLoadedEventEnd),
              loadEventEnd: Math.round(nav.loadEventEnd),
              transferSize: Math.round(nav.transferSize || 0),
              encodedBodySize: Math.round(nav.encodedBodySize || 0)
            } : null,
            paints: paints.map((entry) => ({name: entry.name, startTime: Math.round(entry.startTime)})),
            resourceKinds: byKind,
            slowResources,
            dom: {
              nodes: document.getElementsByTagName('*').length,
              images: imgs.length,
              imageSrc: imgs.filter((img) => img.currentSrc || img.src).length,
              deferredImageSrc: imgs.filter((img) => img.dataset && img.dataset.src).length,
              rowListActiveNodes: document.querySelector('#row-list')
                ? document.querySelector('#row-list').getElementsByTagName('*').length
                : null,
              rowListTemplateNodes: document.querySelector('#row-list-template')
                ? document.querySelector('#row-list-template').content.querySelectorAll('*').length
                : null
            }
          };
        })()
        """,
    ).get("result", {}).get("value", {})

    perf = {
        item.get("name"): item.get("value")
        for item in client.call("Performance.getMetrics").get("metrics", [])
    }
    metrics["wallMs"] = wall_ms
    metrics["chromeMetrics"] = {
        "JSHeapUsedSize": perf.get("JSHeapUsedSize"),
        "Nodes": perf.get("Nodes"),
        "LayoutCount": perf.get("LayoutCount"),
        "RecalcStyleCount": perf.get("RecalcStyleCount"),
    }
    return metrics


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--chrome", default=DEFAULT_CHROME)
    parser.add_argument("--settle-seconds", type=float, default=1.5)
    parser.add_argument("--paths", default=",".join(DEFAULT_PATHS))
    parser.add_argument("--keep-profile", action="store_true")
    args = parser.parse_args()

    port = find_free_port()
    profile_dir = tempfile.mkdtemp(prefix="calibre-nav-profile-")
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
    chrome = subprocess.Popen(chrome_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = None
    try:
        wait_for_json(f"http://127.0.0.1:{port}/json/version")
        target = request_json(f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT")
        client = CdpClient(target["webSocketDebuggerUrl"])
        client.call("Page.enable")
        client.call("Runtime.enable")
        client.call("Network.enable")
        client.call("Log.enable")
        client.call("Performance.enable")

        base = args.base_url.rstrip("/")
        login(client, base, args.username, args.password)
        paths = [item.strip() for item in args.paths.split(",") if item.strip()]
        results = []
        for path in paths:
            url = urllib.parse.urljoin(base + "/", path.lstrip("/"))
            try:
                result = collect_navigation(client, url, args.settle_seconds)
                result["path"] = path
                results.append(result)
            except Exception as exc:  # noqa: BLE001 - probe should finish remaining paths
                results.append({"path": path, "error": str(exc)})
        print(json.dumps({"baseUrl": base, "results": results}, ensure_ascii=False, indent=2))
        return 0
    finally:
        if client is not None:
            client.close()
        chrome.terminate()
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.kill()
        if not args.keep_profile:
            shutil.rmtree(profile_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
