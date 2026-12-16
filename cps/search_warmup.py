"""Best-effort model warm-up, scoped to the configured Ollama embedder."""
import logging
import math
import threading
import time

from . import search_breaker, search_meilisearch as meili


_RETRY_SECONDS = 5
_lock = threading.Lock()
_status = "never"
_warm_at = None
log = logging.getLogger(__name__)


def _target():
    cfg = meili.app_config
    if not meili.is_enabled() or not getattr(cfg, "ai_search_enabled", False):
        return None
    url = (getattr(cfg, "ai_embeddings_url", None) or "").rstrip("/")
    model = getattr(cfg, "ai_embeddings_model", None)
    if model and url.endswith(("/api/embed", "/api/embeddings")):
        return url, model, getattr(cfg, "ai_embedder_name", None) or "ollama"
    return None


def stats():
    with _lock:
        return dict(warm_status=_status if _target() else "disabled", warm_at=_warm_at)


def _probe(target):
    url, model, name = target
    if not meili._same_ollama_embedder(name) or target != _target():
        return False
    # Do not change the Ollama server default or send any library metadata.
    legacy = url.endswith("/api/embeddings")
    payload = {"model": model, "keep_alive": "24h", "prompt" if legacy else "input": "Calibre-Web"}
    response = meili.requests.post(url, json=payload, timeout=(3, 30), allow_redirects=False)
    response.raise_for_status()
    data = response.json()
    vector = data["embedding"] if legacy else data["embeddings"][0]
    if not (isinstance(vector, list) and vector and all(math.isfinite(v) for v in vector)):
        return False
    if target != _target():
        return False
    search_breaker.ai(meili.app_config).warmed()
    return True


def _finish(status):
    global _status, _warm_at
    with _lock:
        _status = status
        _warm_at = time.time()
    if status == "failed":
        log.warning("Search model warm-up failed. Search will load the model on demand.")


def _worker():
    for attempt in range(2):
        if attempt:
            time.sleep(_RETRY_SECONDS)
        try:
            target = _target()
            if not target:
                _finish("disabled")
                return
            if _probe(target):
                _finish("ok")
                return
        except Exception:
            # A transient endpoint or model failure must not interrupt startup
            # or maintenance. Never log endpoint responses or credentials.
            continue
    _finish("failed")


def warm_async():
    """Schedule at most one probe per process. No I/O on the caller's thread."""
    global _status
    with _lock:
        if _status == "running" or not _target():
            return False
        _status = "running"
    try:
        threading.Thread(name="search-warmup", target=_worker, daemon=True).start()
    except (RuntimeError, OSError):
        _finish("failed")
        return False
    return True
