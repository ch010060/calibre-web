"""Bounded, process-local AI candidates and separate account-bound paging snapshots."""
from array import array
from collections import OrderedDict
from hashlib import sha256
from secrets import token_urlsafe
from threading import Event, Lock
from time import monotonic, perf_counter

from . import config

_CAPACITY = 256
_lock = Lock()
_candidates = OrderedDict()
_inflight = {}
_vectors = OrderedDict()
_rankings = OrderedDict()
_generation = 0
_counts = dict(hits=0, misses=0, vector_hits=0, vector_misses=0)
_elapsed = 0.0
_samples = 0


def _get(store, key):
    entry = store.pop(key, None)
    if entry and entry[0] > monotonic():
        store[key] = entry
        return entry[1]
    return None


def _put(store, key, value, ttl):
    store[key] = monotonic() + ttl, value
    store.move_to_end(key)
    if len(store) > _CAPACITY:
        store.popitem(last=False)


def clear():
    """Discard in-flight writes as well as already cached entries."""
    global _generation, _elapsed, _samples
    with _lock:
        _generation += 1
        _candidates.clear()
        _vectors.clear()
        _rankings.clear()
        _counts.update(dict.fromkeys(_counts, 0))
        _elapsed = _samples = 0


def warm_async():
    from . import search_warmup
    return search_warmup.warm_async()


def stats():
    from . import search_warmup
    enabled = bool(getattr(config, "config_meilisearch_enabled", False)
                   and getattr(config, "ai_search_enabled", False))
    with _lock:
        now = monotonic()
        for store in (_candidates, _vectors, _rankings):
            for key in [k for k, (end, _) in store.items() if end <= now]:
                del store[key]
        info = dict(_counts, enabled=enabled, size=len(_candidates), capacity=_CAPACITY,
                    vector_size=len(_vectors), vector_capacity=_CAPACITY,
                    avg_ms=round(_elapsed * 1000 / _samples, 1) if _samples else None)
    info.update(search_warmup.stats())
    return info


def save_ranking(scope, ids):
    # Each tab gets its own opaque handle. Bound memory even for unusually broad keywords.
    if not ids or len(ids) > 8192:
        return None
    token = token_urlsafe(18)
    with _lock:
        _put(_rankings, (token, sha256(repr(scope).encode()).digest()), array("q", ids), 1800)
    return token


def ranking(scope, token):
    if not token or len(token) != 24:
        return None
    with _lock:
        ids = _get(_rankings, (token, sha256(repr(scope).encode()).digest()))
    return ids.tolist() if ids else None


class Lookup:
    """Keep only digests, ID arrays and vectors. Never cache visible results or HTML."""

    def __init__(self, cfg, query, revision, embedder, ratio, limit, started):
        self.started = started
        with _lock:
            self.generation = _generation
        scope = tuple(getattr(cfg, key, None) for key in (
            "config_calibre_uuid", "config_calibre_dir", "config_meilisearch_host",
            "config_meilisearch_index", "config_meilisearch_api_key",
            "ai_embeddings_url", "ai_embeddings_model"))
        self.revision = revision
        self.vector_key = sha256(repr((scope, query, embedder, revision[0])).encode()).digest()
        self.key = (self.vector_key, revision[1], ratio, limit)

    def candidates(self):
        key = self.generation, self.key
        with _lock:
            cached = _get(_candidates, self.key)
            pending = _inflight.get(key) if not cached else None
            if not cached and not pending and len(_inflight) < _CAPACITY:
                self.done = Event()
                _inflight[key] = self
        if pending:
            # Bound waiting for a stalled model. Only reuse a validated publication.
            pending.done.wait(0.5)
        with _lock:
            if self.generation != _generation:
                return None
            if pending:
                cached = _get(_candidates, self.key)
            _counts["hits" if cached else "misses"] += 1
        if cached:
            ids, total = cached
            return ids.tolist(), total
        return None

    def vector(self):
        with _lock:
            cached = _get(_vectors, self.vector_key)
            _counts["vector_hits" if cached else "vector_misses"] += 1
        return cached.tolist() if cached else None

    def publish(self, ids, total, vector):
        # A clear while the model was running must not resurrect the previous data.
        with _lock:
            if self.generation != _generation:
                return
            if all(0 <= n < 2**64 for n in ids):
                _put(_candidates, self.key, (array("Q", ids), total), 1800)
            if vector and len(vector) <= 8192 and _get(_vectors, self.vector_key) is None:
                _put(_vectors, self.vector_key, array("d", vector), 86400)

    def finish(self):
        global _elapsed, _samples
        with _lock:
            key = self.generation, self.key
            if _inflight.get(key) is self:
                del _inflight[key]
                self.done.set()
            if self.generation == _generation:
                _elapsed += perf_counter() - self.started
                _samples += 1
