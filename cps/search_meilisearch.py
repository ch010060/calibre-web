import logging
import math
import time
from ipaddress import ip_address
from threading import local
from urllib.parse import urlparse, urlunparse
from typing import Any, Dict, List, Optional, Tuple

try:
    import gevent
    from gevent.threadpool import ThreadPool
except ImportError:
    gevent = None

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore

from . import config as app_config, search_breaker, search_cache


log = logging.getLogger(__name__)

# Only successful semantic requests advance the cold-start hint.
_last_semantic_at = None
_IDLE_SECONDS = 240
_transport = local()

_DOC_TEMPLATE_METADATA = "{{doc.title}} {{doc.series}} {{doc.tags}} {{doc.authors}}"


def is_enabled() -> bool:
    """Return True if Meilisearch integration is enabled in Calibre-Web config."""
    return bool(getattr(app_config, 'config_meilisearch_enabled', False) and
                getattr(app_config, 'config_meilisearch_host', '')) and requests is not None


def _headers(api_key: Optional[str]) -> Dict[str, str]:
    headers = {'Content-Type': 'application/json'}
    if api_key:
        headers['X-Meili-API-Key'] = api_key
        headers['Authorization'] = f"Bearer {api_key}"
    return headers


def _network_call(func, args, *, semantic=False):
    if not gevent or not isinstance(gevent.getcurrent(), gevent.Greenlet):
        return func(*args)
    # Keep the hub's reader/thumbnail pool free even during a model cold start.
    hub = gevent.get_hub()
    name = "semantic" if semantic else "keyword"
    pool = getattr(_transport, name, None)
    if pool is None or pool.hub is not hub:
        pool = ThreadPool(4 if semantic else 2, hub=hub)
        setattr(_transport, name, pool)
    return pool.apply(func, args)


def _index_request(method, url, **kwargs):
    # Reuse connections, never credentials, cookies or a previous revision.
    if not hasattr(_transport, 'session'):
        _transport.session = requests.Session()
    session = _transport.session
    try:
        return session.request(method, url, allow_redirects=False, **kwargs)
    finally:
        session.cookies.clear()


def _keyword_request(query, offset, limit, timeout):
    """No breaker recursion: used for both real queries and lightweight probes."""
    host = getattr(app_config, 'config_meilisearch_host', '')
    if not host or requests is None:
        return None

    api_key = getattr(app_config, 'config_meilisearch_api_key', '') or None
    index = getattr(app_config, 'config_meilisearch_index', 'books') or 'books'
    url = f"{host.rstrip('/')}/indexes/{index}/search"
    resp = _index_request('POST', url, headers=_headers(api_key), json={
        'q': query, 'offset': int(offset or 0), 'limit': int(limit or 60),
        'attributesToRetrieve': ['id'], 'showRankingScore': True,
    }, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _probe_index():
    # No user text, model call or permission-dependent data in this check.
    result = _keyword_request("", 0, 1, 0.7)
    return isinstance(result, dict) and isinstance(result.get("hits"), list)


def _index_failure(circuit, token, error):
    # An unavailable revision endpoint alone does not imply search is down.
    if isinstance(error, requests.ConnectionError) and not isinstance(error, requests.Timeout):
        circuit.fail(token)
    elif (isinstance(error, requests.Timeout)
          or getattr(getattr(error, 'response', None), 'status_code', 0) >= 500):
        try:
            if _probe_index():
                return
        except (requests.RequestException, ValueError):
            pass
        circuit.fail(token)


def search(query: str, offset: int, limit: int) -> Optional[Dict[str, Any]]:
    """Keyword search, including typeahead and manual hybrid fallback."""
    return _network_call(_search, (query, offset, limit))


def _search(query, offset, limit):
    circuit = search_breaker.meili(app_config)
    token = circuit.admit(_probe_index)
    if token is None:
        return None
    try:
        return _keyword_request(query, offset, limit, 5)
    except Exception as ex:  # pragma: no cover
        _index_failure(circuit, token, ex)
        log.warning("Meilisearch query failed: %s", type(ex).__name__)
        return None


def extract_ids(search_response: Dict[str, Any]) -> List[int]:
    hits = search_response.get('hits', []) or []
    ids: List[int] = []
    for h in hits:
        try:
            ids.append(int(h.get('id')))
        except Exception:
            continue
    return ids


# ----------- AI / hybrid helpers -----------

def _normalize_ai_query(query: str) -> str:
    """Normalize AI query without affecting non-AI search behavior.

    This is intentionally minimal and currently only expands a small set of
    known-language synonyms for AI search relevance (see PRD/test-spec).
    """
    q = (query or "").strip()
    if not q:
        return q

    # Minimal AI-only synonym expansion: 中文 <-> 漢語
    if "中文" in q and "漢語" not in q:
        q = f"{q} 漢語"
    elif "漢語" in q and "中文" not in q:
        q = f"{q} 中文"
    return q

def _normalize_meili_embedder_url(url: str) -> str:
    """Return a container-reachable embedder URL for Meili settings.

    Calibre-Web may run on the host, but Meilisearch runs in Docker. Host-local
    URLs such as localhost are often unreachable from the Meili container, so
    normalize loopback endpoints to host.docker.internal when appropriate.
    """
    if not url:
        return url
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        try:
            parsed_ip = ip_address(host)
            localish = parsed_ip.is_loopback
        except Exception:
            localish = host in {"localhost"}
        if localish:
            netloc = "host.docker.internal"
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
            return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))
    except Exception:
        pass
    return url


def _embed(text: str, *, allow_model_load: bool = False, ticket=None) -> Optional[List[float]]:
    """Call local embeddings endpoint (Ollama/TEI) and return a vector.
    Uses app_config.ai_embeddings_url / ai_embeddings_model / ai_timeout_ms.
    Accepts common response shapes.
    """
    url = getattr(app_config, 'ai_embeddings_url', '') or getattr(app_config, 'config_ai_embeddings_url', '')
    model = getattr(app_config, 'ai_embeddings_model', '') or getattr(app_config, 'config_ai_embeddings_model', '')
    timeout_ms = getattr(app_config, 'ai_timeout_ms', None) or getattr(app_config, 'config_ai_timeout_ms', 700)
    if not url or not model or requests is None:
        return None
    payload: Dict[str, Any] = {}
    u = url.rstrip('/')
    # Ollama embeddings API shapes:
    # - /api/embed expects {"input": "..."}
    # - /api/embeddings expects {"prompt": "..."} (some versions return empty for "input")
    if u.endswith('/api/embed'):
        payload = {'model': model, 'input': text}
    elif u.endswith('/api/embeddings') or 'ollama' in u:
        payload = {'model': model, 'prompt': text}
    else:
        # TEI style
        payload = {'inputs': [text], 'model': model}
    try:
        timeout = max(5 if allow_model_load else 1, int(timeout_ms) / 1000.0)
        resp = requests.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        # Ollama: { "embedding": [...] }
        if isinstance(data, dict) and 'embedding' in data:
            vector = data['embedding']
        elif isinstance(data, dict) and data.get('embeddings'):
            vector = data['embeddings'][0]
        elif isinstance(data, dict) and data.get('data'):
            vector = data['data'][0].get('embedding', [])
        else:
            return None
        values = list(map(float, vector))
        if values and all(math.isfinite(v) for v in values):
            if ticket is not None:
                search_breaker.ai(app_config).success(ticket)
            return values
    except Exception as ex:
        # Timeouts and temporary model loading (503) are not evidence of an
        # outage. Maintenance preflights never receive a search ticket.
        log.warning('Embeddings call failed: %s', type(ex).__name__)
        if ticket is not None and not isinstance(ex, requests.Timeout) and (
                isinstance(ex, requests.ConnectionError) or
                getattr(getattr(ex, 'response', None), 'status_code', None) in (500, 502)):
            if search_breaker.ai(app_config).fail(ticket):
                from . import search_warmup
                search_warmup.warm_async()
    return None


def vector_search(embedding: List[float], limit: int = 100) -> Optional[Dict[str, Any]]:
    host = getattr(app_config, 'config_meilisearch_host', '')
    if not host or requests is None:
        return None
    index = getattr(app_config, 'config_meilisearch_index', 'books') or 'books'
    url = f"{host.rstrip('/')}/indexes/{index}/search"
    try:
        resp = requests.post(url,
                             headers=_headers(getattr(app_config, 'config_meilisearch_api_key', '') or None),
                             json={
                                 'q': None,
                                 'limit': int(limit or 100),
                                 'attributesToRetrieve': ['id'],
                                 'vector': embedding,
                             }, timeout=5)
        resp.raise_for_status()
        return resp.json()
    except Exception as ex:  # pragma: no cover
        log.warning('Meilisearch vector search failed: %s', ex)
        return None


def _same_ollama_embedder(name: str) -> bool:
    """Only supply a vector when both sides use the same configured model and endpoint."""
    host = getattr(app_config, 'config_meilisearch_host', '')
    index = getattr(app_config, 'config_meilisearch_index', 'books') or 'books'
    url = getattr(app_config, 'ai_embeddings_url', '')
    model = getattr(app_config, 'ai_embeddings_model', '')
    if not (host and url and model and requests) or not url.rstrip('/').endswith(('/api/embed', '/api/embeddings')):
        return False
    try:
        settings = requests.get(
            f"{host.rstrip('/')}/indexes/{index}/settings/embedders",
            headers=_headers(getattr(app_config, 'config_meilisearch_api_key', '') or None), timeout=1)
        settings.raise_for_status()
        remote = settings.json()[name]
        return (remote.get('source') == 'ollama' and remote.get('model') == model
                and remote.get('url') in (url, _normalize_meili_embedder_url(url)))
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        return False


def _index_revision():
    """Check external replacements and settings changes, even when this process was idle."""
    circuit = search_breaker.meili(app_config)
    token = circuit.admit(_probe_index)
    if token is None:
        return None
    host = getattr(app_config, 'config_meilisearch_host', '')
    index = getattr(app_config, 'config_meilisearch_index', '') or 'books'
    try:
        response = _index_request(
            'GET', f"{host.rstrip('/')}/indexes/{index}", timeout=1,
            headers=_headers(getattr(app_config, 'config_meilisearch_api_key', '') or None))
        response.raise_for_status()
        if response.status_code == 200:
            info = response.json()
            if (info.get("uid") == index and info.get("primaryKey") == "id"
                    and all(isinstance(info.get(k), str) and info[k] for k in ("createdAt", "updatedAt"))):
                return info["createdAt"], info["updatedAt"]
    except requests.RequestException as ex:
        _index_failure(circuit, token, ex)
    except (ValueError, AttributeError):
        pass
    return None


def ai_hybrid_search(query: str, status=None) -> Tuple[List[int], int]:
    """Return ordered ids and total.
    Prefer Meilisearch-native hybrid (embedder configured).
    Fallback to manual keyword+vector blend if hybrid is not available.
    """
    # Keep blocking HTTP and cache waits off the gevent hub. No ORM or request context in the worker.
    return _network_call(_ai_hybrid_search, (query, status), semantic=True)


def _ai_hybrid_search(query, status):
    # Per-call diagnostics only. Never share a fallback flag between requests.
    if status is None:
        status = {}
    query = _normalize_ai_query(query)
    ratio_percent = getattr(app_config, 'ai_semantic_ratio', 50) or 50
    ratio = max(0.0, min(1.0, float(ratio_percent) / 100.0))
    # One ID-only candidate window per source. Fetch enough to refill the
    # reranking window after account restrictions and deleted IDs are removed.
    candidate_limit = 1000
    embedder = getattr(app_config, 'ai_embedder_name', None) or 'ollama'
    lookup = None
    if query and ratio > 0 and getattr(app_config, 'config_meilisearch_enabled', False) and is_enabled():
        started = time.perf_counter()
        revision = _index_revision()
        if search_breaker.meili(app_config).snapshot()['state'] != 'closed':
            status['degraded'] = True
            return [], 0
        if revision:
            lookup = search_cache.Lookup(app_config, query, revision, embedder, ratio, candidate_limit, started)
    try:
        circuit = search_breaker.ai(app_config)
        ticket = circuit.admit(lambda: _embed("Calibre-Web", allow_model_load=True))
        if ticket is None:
            status.update(degraded=True, keyword_only=True)
            return [], 0
        if lookup:
            cached = lookup.candidates()
            if cached:
                return cached
        return _fetch_hybrid(query, ratio, embedder, candidate_limit, lookup, status, ticket)
    finally:
        if lookup:
            lookup.finish()


def _fetch_hybrid(query, ratio, embedder, candidate_limit, lookup, status, ticket):
    global _last_semantic_at
    kw_weight = 1.0 - ratio
    attempted_embedding = False
    emb = None
    try:
        # A cancelled request can also abort Ollama's model load. After idle
        # time use the configured direct timeout before starting hybrid search.
        options = dict(embedder_name=embedder, semantic_ratio=ratio, limit=candidate_limit)
        last = _last_semantic_at
        idle = last is None or time.monotonic() - last >= _IDLE_SECONDS
        hs = None
        supplied = None
        if query and ratio > 0 and (idle or lookup) and _same_ollama_embedder(embedder):
            attempted_embedding = True
            emb = (lookup.vector() if lookup else None) or _embed(query, allow_model_load=True, ticket=ticket)
            if not emb and search_breaker.ai(app_config).snapshot()['state'] != 'closed':
                status.update(degraded=True, keyword_only=True)
                return [], 0
            if emb:
                hs = hybrid_search(query, vector=emb, **options)
                if hs:
                    supplied = emb
        if not hs:
            hs = hybrid_search(query, **options)
        # A cold Ollama model can exceed Meilisearch's internal deadline. The
        # response is still HTTP 200 with keyword hits. Retry once with the
        # query vector, keeping the original response if recovery fails.
        if (not attempted_embedding and not idle and query and ratio > 0 and hs and hs.get('semanticHitCount') == 0
                and (hs.get('processingTimeMs') or 0) >= 1000 and _same_ollama_embedder(embedder)):
            attempted_embedding = True
            emb = _embed(query, allow_model_load=True, ticket=ticket)
            if emb:
                recovered = hybrid_search(query, vector=emb, **options)
                if recovered and recovered.get('hits') and (recovered.get('semanticHitCount') or 0) > 0:
                    hs = recovered
                    supplied = emb
        if hs and hs.get('hits'):
            if (hs.get('semanticHitCount') or 0) > 0:
                _last_semantic_at = time.monotonic()
                if supplied is None:
                    search_breaker.ai(app_config).success(ticket)
            ids = extract_ids(hs)
            total = int(hs.get('estimatedTotalHits') or hs.get('nbHits') or len(ids))
            if ids:
                if not (hs.get('semanticHitCount') or 0):
                    status['degraded'] = True
                if (lookup and (hs.get('semanticHitCount') or 0) > 0
                        and _index_revision() == lookup.revision):
                    lookup.publish(ids, total, supplied)
                return ids, total
    except Exception as ex:  # pragma: no cover
        log.warning('Hybrid search failed, will fallback: %s', ex)

    # Fallback: manual keyword + vector blend.
    # Use _rankingScore from Meilisearch when available (showRankingScore=True is set
    # in search()); fall back to a positional proxy for older Meilisearch versions.
    kw = search(query, 0, candidate_limit) or {}
    if not kw and search_breaker.meili(app_config).snapshot()['state'] != 'closed':
        status['degraded'] = True
        return [], 0
    kw_hits = kw.get('hits', []) or []
    kw_scores: Dict[int, float] = {}
    ids_kw: List[int] = []
    for h in kw_hits:
        try:
            i = int(h.get('id'))
        except Exception:
            continue
        ids_kw.append(i)
        rs = h.get('_rankingScore')
        kw_scores[i] = float(rs) if rs is not None else (1.0 - (len(ids_kw) - 1) / max(1.0, float(len(kw_hits))))

    vec_scores: Dict[int, float] = {}
    if not attempted_embedding:
        try:
            emb = _embed(query, ticket=ticket)
        except Exception:
            emb = None
    vs = None
    if emb:
        vs = vector_search(emb, limit=candidate_limit)
    if vs is not None:
        vhits = vs.get('hits', []) or []
        ids_vec: List[int] = []
        for h in vhits:
            try:
                i = int(h.get('id'))
            except Exception:
                continue
            ids_vec.append(i)
            rs = h.get('_rankingScore')
            vec_scores[i] = float(rs) if rs is not None else (1.0 - (len(ids_vec) - 1) / max(1.0, float(len(vhits))))

    # Merge and blend using the configured semantic ratio.
    if vs is None or not kw or not ratio:
        status['degraded'] = True
    all_ids: List[int] = []
    seen = set()
    for i in ids_kw + list(vec_scores.keys()):
        if i not in seen:
            seen.add(i)
            all_ids.append(i)
    blended: List[Tuple[int, float]] = []
    for i in all_ids:
        s = kw_weight * kw_scores.get(i, 0.0) + ratio * vec_scores.get(i, 0.0)
        blended.append((i, s))
    blended.sort(key=lambda x: x[1], reverse=True)
    ordered_ids = [i for i, _ in blended]
    total = int(kw.get('estimatedTotalHits') or kw.get('nbHits') or len(ordered_ids))
    return ordered_ids, total


def hybrid_search(query: str, embedder_name: str = 'ollama', semantic_ratio: float = 0.5,
                  limit: int = 100, vector: Optional[List[float]] = None) -> Optional[Dict[str, Any]]:
    """Call Meilisearch /search with hybrid parameters using configured embedder.
    Requires the index to have an embedder configured under the same name.
    """
    host = getattr(app_config, 'config_meilisearch_host', '')
    if not host or requests is None:
        return None
    index = getattr(app_config, 'config_meilisearch_index', 'books') or 'books'
    url = f"{host.rstrip('/')}/indexes/{index}/search"
    try:
        # Hybrid search may block on the embedder call; give it extra headroom.
        timeout_ms = getattr(app_config, 'ai_timeout_ms', None) or getattr(app_config, 'config_ai_timeout_ms', 700)
        timeout_s = max(10.0, float(timeout_ms) / 1000.0 + 5.0)
        payload = {
            'q': query or '',
            'limit': int(limit or 100),
            'attributesToRetrieve': ['id'],
            'hybrid': {
                'semanticRatio': float(semantic_ratio),
                'embedder': embedder_name or 'ollama',
            },
        }
        if vector:
            payload['vector'] = vector
        log.info("[AI-HYBRID] host=%s index=%s embedder=%s ratio=%.2f", host, index, embedder_name, float(semantic_ratio))
        resp = requests.post(url, headers=_headers(getattr(app_config, 'config_meilisearch_api_key', '') or None), json=payload, timeout=timeout_s)
        resp.raise_for_status()
        return resp.json()
    except Exception as ex:  # pragma: no cover
        try:
            log.warning('Meilisearch hybrid search failed: %s', ex)
        except Exception:
            pass
        return None


def ensure_index_with_vectors(vector_dim: int) -> bool:
    """Ensure the configured Meilisearch index exists and has a vector store of given size.
    Returns True on success or if already configured, False on failure.
    """
    host = getattr(app_config, 'config_meilisearch_host', '')
    index = getattr(app_config, 'config_meilisearch_index', 'books') or 'books'
    if not host or requests is None or not index:
        return False
    headers = _headers(getattr(app_config, 'config_meilisearch_api_key', '') or None)
    try:
        # Create index if missing
        r = requests.get(f"{host.rstrip('/')}/indexes/{index}", headers=headers, timeout=5)
        if r.status_code == 404:
            requests.post(f"{host.rstrip('/')}/indexes", headers=headers, json={"uid": index}, timeout=5)
        # If embedders are configured, skip vector store patch (native hybrid manages it)
        try:
            e = requests.get(f"{host.rstrip('/')}/indexes/{index}/settings/embedders", headers=headers, timeout=5)
            if e.status_code == 200 and e.json():
                return True
        except Exception:
            pass
        # Patch vector store size
        s = requests.patch(
            f"{host.rstrip('/')}/indexes/{index}/settings",
            headers=headers,
            json={"vectorStore": {"size": int(vector_dim)}},
            timeout=5,
        )
        s.raise_for_status()
        return True
    except Exception as ex:  # pragma: no cover
        log.warning("Failed to ensure vector store on index '%s': %s", index, ex)
        return False


def ensure_embedder_on_index(embedder_name: str, url: str, model: str) -> bool:
    """Ensure the configured Meilisearch index has an embedder entry.
    If an embedder already exists but differs from the requested config, update it.
    Returns True on success.
    """
    host = getattr(app_config, 'config_meilisearch_host', '')
    index = getattr(app_config, 'config_meilisearch_index', 'books') or 'books'
    if not host or requests is None or not embedder_name or not url or not model:
        return False
    headers = _headers(getattr(app_config, 'config_meilisearch_api_key', '') or None)
    try:
        # Choose provider source heuristically (default to ollama)
        source = 'ollama'
        try:
            lu = (url or '').lower()
            if 'text-embeddings-inference' in lu:
                source = 'text-embeddings-inference'
            elif lu.endswith('/embeddings') and 'ollama' not in lu and '11434' not in lu:
                # generic /embeddings endpoint
                source = 'text-embeddings-inference'
        except Exception:
            source = 'ollama'

        max_bytes = int(getattr(app_config, 'ai_doc_template_max_bytes', 0) or 1000)
        desired = {
            "source": source,
            "url": _normalize_meili_embedder_url(url),
            "model": model,
            "documentTemplate": _DOC_TEMPLATE_METADATA,
            "documentTemplateMaxBytes": max_bytes,
        }

        # If settings already contain this embedder with the desired config, skip
        e = requests.get(f"{host.rstrip('/')}/indexes/{index}/settings/embedders", headers=headers, timeout=5)
        if e.status_code == 200:
            try:
                cur = e.json() or {}
            except Exception:
                cur = {}
            existing = cur.get(embedder_name) if isinstance(cur, dict) else None
            if isinstance(existing, dict):
                same = True
                for k, v in desired.items():
                    if str(existing.get(k) or "") != str(v or ""):
                        same = False
                        break
                if same:
                    return True

        # Patch embedders with provided configuration
        payload = {
            "embedders": {
                embedder_name: desired
            }
        }
        s = requests.patch(f"{host.rstrip('/')}/indexes/{index}/settings", headers=headers, json=payload, timeout=5)
        s.raise_for_status()
        return True
    except Exception as ex:  # pragma: no cover
        log.warning("Failed to ensure embedder on index '%s': %s", index, ex)
        return False


def remove_stale_embedders(keep_name: str) -> int:
    """Remove all embedders from the index except keep_name.

    Duplicate embedders (e.g. an ollama2 left over from config experiments) each trigger
    a full Ollama embedding pass per document, doubling compute for no benefit.
    Returns the number of embedders removed; 0 if nothing to do or on failure.
    """
    host = getattr(app_config, 'config_meilisearch_host', '')
    index = getattr(app_config, 'config_meilisearch_index', 'books') or 'books'
    if not host or requests is None or not keep_name:
        return 0
    headers = _headers(getattr(app_config, 'config_meilisearch_api_key', '') or None)
    try:
        e = requests.get(f"{host.rstrip('/')}/indexes/{index}/settings/embedders", headers=headers, timeout=5)
        if e.status_code != 200:
            return 0
        cur = e.json() or {}
        stale = [name for name in (cur if isinstance(cur, dict) else {}) if name != keep_name]
        if not stale:
            return 0
        log.info("Removing stale embedder(s) from index '%s': %s", index, stale)
        # Setting an embedder entry to null removes it (JSON merge patch semantics).
        patch = {"embedders": {name: None for name in stale}}
        s = requests.patch(f"{host.rstrip('/')}/indexes/{index}/settings", headers=headers, json=patch, timeout=10)
        s.raise_for_status()
        return len(stale)
    except Exception as ex:  # pragma: no cover
        log.warning("Failed to remove stale embedders from index '%s': %s", index, ex)
        return 0


def get_embedding_coverage() -> Optional[Dict[str, Any]]:
    """Return {'total': N, 'embedded': M} from Meilisearch index stats, or None on failure.

    Meilisearch v1.6+ reports per-embedder embedded document counts in the index stats
    endpoint.  When embedded < total, books without vectors are suppressed at high
    semanticRatio and the operator should re-run reindex or check the embedder config.
    """
    host = getattr(app_config, 'config_meilisearch_host', '')
    if not host or requests is None:
        return None
    index = getattr(app_config, 'config_meilisearch_index', 'books') or 'books'
    headers = _headers(getattr(app_config, 'config_meilisearch_api_key', '') or None)
    try:
        r = requests.get(f"{host.rstrip('/')}/indexes/{index}/stats", headers=headers, timeout=5)
        r.raise_for_status()
        data = r.json()
        total = int(data.get('numberOfDocuments') or 0)
        # Meilisearch v1.10+ returns numberOfEmbeddedDocuments at the top level.
        embedded = int(data.get('numberOfEmbeddedDocuments') or 0)
        if not embedded:
            # Fallback: older API shape nests counts under an 'embedders' key.
            for emb_stats in (data.get('embedders') or {}).values():
                if isinstance(emb_stats, dict):
                    n = emb_stats.get('numberOfEmbeddedDocuments', 0)
                    if n:
                        embedded = max(embedded, int(n))
        return {
            'total': total,
            'embedded': embedded,
            'total_embeddings': int(data.get('numberOfEmbeddings') or 0),
        }
    except Exception as ex:  # pragma: no cover
        log.warning('Failed to fetch embedding coverage stats: %s', ex)
        return None


def external_rerank(query: str, passages: List[str], topn: int = 20) -> Optional[List[int]]:
    """POST to the configured cross-encoder reranker and return re-ordered indices.

    Sends {"query": ..., "texts": [...], "top_n": N} to ai_rerank_url.
    Accepts response as a list or {"results": [...]} of {"index": N, "score": F} objects.
    Returns a list of indices into `passages` sorted by descending score, or None on failure.
    """
    url = getattr(app_config, 'ai_rerank_url', '') or ''
    if not url or requests is None:
        return None
    timeout_ms = getattr(app_config, 'ai_rerank_timeout_ms', None) or 2000
    try:
        resp = requests.post(
            url,
            json={'query': query, 'texts': passages[:topn], 'top_n': topn},
            timeout=max(1, int(timeout_ms) / 1000.0),
        )
        resp.raise_for_status()
        data = resp.json()
        results = data if isinstance(data, list) else (data.get('results') or data.get('data') or [])
        scored: List[tuple] = []
        for item in results:
            if isinstance(item, dict):
                idx = item.get('index')
                score = item.get('score') or item.get('relevance_score') or 0.0
                if idx is not None:
                    scored.append((int(idx), float(score)))
        if not scored:
            return None
        scored.sort(key=lambda x: x[1], reverse=True)
        return [idx for idx, _ in scored]
    except Exception as ex:  # pragma: no cover
        log.warning('External reranker call failed: %s', ex)
        return None
