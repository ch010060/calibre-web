"""Process-local search availability. Never retain queries, results or accounts."""
from functools import lru_cache
from math import ceil
from threading import Lock
from time import monotonic


class Circuit:
    """One caller probes after cooldown. No network I/O under the lock."""

    def __init__(self, delays, threshold=1):
        self._lock = Lock()
        self._delays = delays
        self._threshold = threshold
        self._generation = 0
        self._failures = 0
        self._step = 0
        self._until = None
        self._probing = False

    def snapshot(self):
        with self._lock:
            if self._until is None:
                return dict(state="closed", retry_after=0)
            remaining = max(0, ceil(self._until - monotonic()))
            state = "half_open" if self._probing else ("open" if remaining else "ready")
            return dict(state=state, retry_after=remaining)

    def _trip(self):
        self._until = monotonic() + self._delays[self._step]
        self._step = min(self._step + 1, len(self._delays) - 1)
        self._generation += 1
        self._failures = 0

    def fail(self, token):
        """Ignore late completions from requests started before an outage."""
        with self._lock:
            if token != self._generation or self._until is not None:
                return False
            self._failures += 1
            if self._failures < self._threshold:
                return False
            self._trip()
            return True

    def success(self, token):
        with self._lock:
            if token == self._generation:
                self._failures = 0

    def warmed(self):
        """A validated background warm-up can restore the model early."""
        with self._lock:
            self._failures = 0
            if self._until is not None and not self._probing:
                self._until = None
                self._step = 0
                self._generation += 1

    def admit(self, probe):
        """Return a generation token, or None to use the fallback immediately."""
        with self._lock:
            if self._until is None:
                return self._generation
            if self._probing or monotonic() < self._until:
                return None
            self._probing = True
        healthy = False
        try:
            healthy = bool(probe())
        except Exception:
            # The probe is best effort. Do not log endpoint responses.
            pass
        finally:
            with self._lock:
                self._probing = False
                if healthy:
                    self._until = None
                    self._step = 0
                    self._generation += 1
                else:
                    self._trip()
                token = self._generation if healthy else None
        return token


@lru_cache(maxsize=8)
def _index(host, index):
    return Circuit((15, 30, 60, 120))


@lru_cache(maxsize=8)
def _model(url, model):
    return Circuit((30,), threshold=2)


def meili(cfg):
    return _index(getattr(cfg, "config_meilisearch_host", ""), getattr(cfg, "config_meilisearch_index", "books"))


def ai(cfg):
    return _model(getattr(cfg, "ai_embeddings_url", "") or getattr(cfg, "config_ai_embeddings_url", ""),
                  getattr(cfg, "ai_embeddings_model", "") or getattr(cfg, "config_ai_embeddings_model", ""))


def snapshot(cfg):
    return dict(meili=meili(cfg).snapshot(), ai=ai(cfg).snapshot())
