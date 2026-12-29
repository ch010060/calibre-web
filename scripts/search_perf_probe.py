"""Time one synchronous Flask search in an isolated, single-client benchmark.

Use after initializing the test app. The temporary hooks are process-wide,
so never install them in a running service. Stage totals overlap (e.g. HTTP
during revision checks). No query, URL, book ID or account is recorded.
"""
import gc
from contextlib import ExitStack, contextmanager
from time import perf_counter
from unittest.mock import patch


@contextmanager
def measure_search():
    from cps import search

    sample = dict(http=0., revision=0., keyword=0., smart=0., exact=0.,
                  template=0., assemble=0., gc=0., gc2=0., hits="unknown")
    collecting = None
    assembling = None

    def collect(phase, info):
        nonlocal collecting
        if phase == "start":
            collecting = perf_counter()
        elif collecting is not None:
            elapsed = (perf_counter() - collecting) * 1000
            sample["gc"] += elapsed
            if info["generation"] == 2:
                sample["gc2"] += elapsed

    def watch(module, name, key):
        original = getattr(module, name)

        def timed(*args, **kwargs):
            nonlocal assembling
            start = perf_counter()
            if key == "template":
                if assembling is not None:
                    sample["assemble"] = (start - assembling) * 1000
                count = kwargs.get("result_count") or 0
                sample["hits"] = "0" if not count else "1-60" if count <= 60 else "61-300" if count <= 300 else "301+"
            try:
                return original(*args, **kwargs)
            finally:
                end = perf_counter()
                sample[key] += (end - start) * 1000
                if key in ("keyword", "smart", "exact"):
                    assembling = end

        stack.enter_context(patch.object(module, name, timed))

    with ExitStack() as stack:
        watch(search.meili.requests.Session, "send", "http")
        watch(search.meili, "_index_revision", "revision")
        watch(search.meili, "ai_hybrid_search", "smart")
        watch(search, "_keyword_ids", "keyword")
        watch(search.search_exact, "resolve", "exact")
        watch(search, "render_title_template", "template")
        gc.callbacks.append(collect)
        stack.callback(gc.callbacks.remove, collect)
        start = perf_counter()
        try:
            yield sample
        finally:
            sample["total"] = (perf_counter() - start) * 1000
