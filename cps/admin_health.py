"""Passive, on-demand admin probes. Never call from a search or reader request."""
import http.client
import json
import os
import shutil
import ssl
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

_TTL = 60
_TIMEOUT = 2
_MAX_BODY = 1024 * 1024
_lock = threading.Lock()
_started = None
_last = None


class _Targets(NamedTuple):
    app: str
    library: str
    meili: str
    embed: str
    model: str
    origin: str


def _service(url, path):
    """Only use operator-configured destinations, no redirects, proxies or ambient credentials."""
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or (not path and parts.scheme != "https")):
        raise ValueError("invalid service configuration")
    client = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = client(parts.hostname, parts.port, timeout=_TIMEOUT)
    try:
        if not path:
            conn.connect()
            expiry = ssl.cert_time_to_seconds(conn.sock.getpeercert()["notAfter"])
            conn.request("HEAD", parts.path.rstrip("/") + "/login")
            return expiry, conn.getresponse().status
        conn.request("GET", parts.path.rstrip("/") + path)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("service unavailable")
        data = response.read(_MAX_BODY + 1)
        if len(data) > _MAX_BODY:
            raise ValueError("oversized service response")
        return json.loads(data)
    finally:
        conn.close()


def _has_model(data, model):
    names = {model}
    if model.endswith(":latest"):
        names.add(model[:-7])
    elif ":" not in model.rsplit("/", 1)[-1]:
        names.add(model + ":latest")
    return any(item.get("name") in names or item.get("model") in names for item in data["models"])


def _search(target):
    if not target.meili:
        return "disabled", "disabled"
    try:
        meili = "ok" if _service(target.meili, "/health")["status"] == "available" else "error"
    except Exception:
        meili = "error"
    # Keep availability checks independent of the search breaker and warm-up state.
    embed = target.embed.rstrip("/")
    if not embed.endswith(("/api/embed", "/api/embeddings")):
        return meili, "disabled"
    host = embed.rsplit("/api/", 1)[0]
    try:
        if not _has_model(_service(host, "/api/tags"), target.model):
            return meili, "missing"
        return meili, "ok" if _has_model(_service(host, "/api/ps"), target.model) else "idle"
    except Exception:
        return meili, "error"


def _disk(kind, file, seen=None):
    result = dict(kind=kind, name="", state="disabled", total=None, free=None, used_pct=None)
    if not file:
        return result
    try:
        path = Path(file).resolve(strict=True)
        if not path.is_file():
            raise FileNotFoundError
        volume = next((p for p in path.parents if p.is_mount()), None)
        # On macOS an unplugged drive can leave an ordinary directory under /Volumes.
        if not volume or (path.parts[:2] == ("/", "Volumes") and len(volume.parts) < 3):
            raise FileNotFoundError
        device = path.parent.stat().st_dev
        if seen is not None and device in seen:
            return None
        total, _, free = shutil.disk_usage(path.parent)
        if total <= 0:
            raise OSError
        if seen is not None:
            seen.add(device)
        used = 100 * (1 - free / total)
        critical = used >= 95 or free < 1024 ** 3
        warning = used >= 80 or free < 5 * 1024 ** 3
        result.update(name=volume.name or volume.anchor, total=total, free=free, used_pct=round(used, 1),
                      state="error" if critical else "warn" if warning else "ok")
    except (OSError, ValueError, RuntimeError):
        result["state"] = "missing"
    return result


def _renewal(path, tls):
    # Read only the last check from the optional launcher log. Never expose raw log data.
    try:
        log = Path(path)
        if not log.is_absolute() or not log.is_file():
            raise ValueError
        with log.open("rb") as fp:
            fp.seek(max(0, os.fstat(fp.fileno()).st_size - 4096))
            line = fp.read(4096).decode("utf-8", errors="replace").splitlines()[-1]
        stamp, message = line.split(" ", 1)
        checked = datetime.fromisoformat(stamp).astimezone(timezone.utc)
        tls["renewal_at"] = checked.isoformat()
        if "HTTPS chain and certificate verified" in message:
            age = time.time() - checked.timestamp()
            tls["renewal"] = "ok" if 0 <= age < 26 * 3600 else "warn"
        elif "fail" in message.lower() or "error" in message.lower():
            tls["renewal"] = "error"
        else:
            tls["renewal"] = "unknown"
    except (OSError, ValueError, TypeError, IndexError, OverflowError):
        tls["renewal"] = "unknown"


def _https(target, tls):
    """Prefer an explicit local proxy over the configured household origin. Never use the Host header."""
    origin = target.origin
    settings = Path(target.app).with_name(".admin-health.json")
    try:
        if settings.is_file():
            with settings.open("rb") as fp:
                cfg = json.loads(fp.read(8192))
            origin = cfg.get("url") or origin
            if cfg.get("tls_log"):
                _renewal(cfg["tls_log"], tls)
        if not origin:
            return "disabled"
        expiry, code = _service(origin, "")
        days = int((expiry - time.time()) // 86400)
        tls.update(days=days, expires_at=datetime.fromtimestamp(expiry, timezone.utc).isoformat())
        if not 200 <= code < 400 or days <= 7:
            return "error"
        return "warn" if days <= 14 else "ok"
    except Exception:
        return "error"


def _empty():
    return dict(services=dict(meili="unknown", ollama="unknown", https="unknown"),
                tls=dict(days=None, expires_at=None, renewal="disabled", renewal_at=None),
                disks=[], checked_at=None)


def _collect(target):
    global _started, _last
    result = _empty()
    try:
        seen = set()
        for kind, file in (("app", target.app), ("library", target.library)):
            row = _disk(kind, file, seen)
            if row is not None:
                result["disks"].append(row)
        services = result["services"]
        services["meili"], services["ollama"] = _search(target)
        services["https"] = _https(target, result["tls"])
        result["checked_at"] = datetime.now(timezone.utc).isoformat()
    finally:
        with _lock:
            _last = target, time.monotonic(), result
            _started = None


def status(config, app_path, worker_alive, origin=None):
    """Return immediately. Only the admin endpoint starts a bounded, single-flight refresh."""
    global _started
    enabled = getattr(config, "config_meilisearch_enabled", False)
    library = getattr(config, "config_calibre_dir", None)
    local = library and not getattr(config, "config_use_google_drive", False)
    target = _Targets(str(app_path), os.path.join(library, "metadata.db") if local else "",
                      (getattr(config, "config_meilisearch_host", "") or "") if enabled else "",
                      (getattr(config, "ai_embeddings_url", "") or "") if getattr(config, "ai_search_enabled", False) else "",
                      getattr(config, "ai_embeddings_model", "") or "", origin or "")
    with _lock:
        age, result = float("inf"), _empty()
        if _last and _last[0] == target:
            age, result = time.monotonic() - _last[1], _last[2]
        if age >= _TTL and _started is None:
            _started = time.monotonic()
            try:
                threading.Thread(name="admin-health", target=_collect, args=(target,), daemon=True).start()
            except (RuntimeError, OSError):
                _started = None
        pending = _started is not None and time.monotonic() - _started < 20
    services = dict(result["services"], app="ok", worker="ok" if worker_alive else "error")
    stale = age >= _TTL * 2 if result["checked_at"] else not pending
    return dict(result, services=services, pending=pending, stale=stale)
