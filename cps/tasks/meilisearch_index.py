# -*- coding: utf-8 -*-

from typing import List, Dict, Any

from cps import logger, db, config
from cps.services.worker import CalibreTask
from cps.search_meilisearch import is_enabled as meili_enabled

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore


class TaskReindexMeilisearch(CalibreTask):
    def __init__(self):
        super(TaskReindexMeilisearch, self).__init__('Reindex Meilisearch')
        self.log = logger.create()

    @property
    def name(self):
        return 'Reindex Meilisearch'

    @property
    def is_cancellable(self):
        return False

    def run(self, worker_thread):
        if not meili_enabled() or requests is None:
            self._handleSuccess()
            return

        host = (config.config_meilisearch_host or '').rstrip('/')
        index = config.config_meilisearch_index or 'books'
        api_key = config.config_meilisearch_api_key or None

        headers = {'Content-Type': 'application/json'}
        if api_key:
            headers['X-Meili-API-Key'] = api_key
            headers['Authorization'] = f"Bearer {api_key}"

        # Ensure index exists with proper primary key
        try:
            r = requests.get(f"{host}/indexes/{index}", headers=headers, timeout=5)
            if r.status_code == 404:
                c = requests.post(f"{host}/indexes", headers=headers,
                                  json={"uid": index, "primaryKey": "id"}, timeout=10)
                c.raise_for_status()
        except Exception as ex:
            self._handleError(f"Failed to ensure Meilisearch index '{index}': {ex}")
            return

        # Configure searchableAttributes priority so title/tags rank above description.
        # filterableAttributes enables tag/author/series facet filtering.
        # This PATCH is idempotent and safe to repeat on every reindex.
        try:
            requests.patch(
                f"{host}/indexes/{index}/settings",
                headers=headers,
                json={
                    "searchableAttributes": ["title", "tags", "series", "authors", "publisher", "comments"],
                    "filterableAttributes": ["tags", "authors", "series"],
                },
                timeout=10,
            )
        except Exception as ex:
            self.log.warning("Could not update index settings (non-fatal): %s", ex)

        # Remove duplicate embedders that differ from the configured one.
        # Two embedders with the same model double Ollama compute for every document.
        try:
            from cps.search_meilisearch import remove_stale_embedders
            embedder_name = getattr(config, 'ai_embedder_name', None) or 'ollama'
            removed = remove_stale_embedders(embedder_name)
            if removed:
                self.log.warning(
                    "Removed %d stale embedder(s) from index '%s'; keeping '%s'. "
                    "Re-run reindex to regenerate vectors under the single embedder.",
                    removed, index, embedder_name,
                )
        except Exception as ex:
            self.log.debug("Could not clean up stale embedders: %s", ex)

        # Build a dedicated CalibreDB session in this worker thread
        local_db = db.CalibreDB(expire_on_commit=False, init=True)
        
        # Fetch all books (no user-specific filters in background tasks)
        try:
            q = local_db.session.query(db.Books).all()
        except Exception as ex:
            self._handleError(f"Failed to read books for indexing: {ex}")
            return

        total = len(q)
        if total == 0:
            self._handleSuccess()
            return

        # Build documents
        def to_doc(b) -> Dict[str, Any]:
            return {
                'id': int(b.id),
                'title': b.title,
                'authors': [a.name for a in b.authors],
                'series': [s.name for s in b.series],
                'tags': [t.name for t in b.tags],
                'publisher': [p.name for p in b.publishers],
                'comments': ' '.join([c.text or '' for c in b.comments]) if hasattr(b, 'comments') else ''
            }

        docs = [to_doc(b) for b in q]

        # Upsert in chunks
        url = f"{host}/indexes/{index}/documents?primaryKey=id"
        chunk = 500
        for i in range(0, total, chunk):
            part = docs[i:i+chunk]
            try:
                resp = requests.post(url, headers=headers, json=part, timeout=30)
                resp.raise_for_status()
            except Exception as ex:
                self._handleError(f"Failed uploading documents to Meilisearch: {ex}")
                return
            self.progress = min(1.0, float(i + len(part)) / float(total))

        # Log embedding coverage so operators know if the embedder has gaps.
        # Meilisearch generates embeddings asynchronously; a gap here means some
        # books will be suppressed at high semanticRatio until the embedder catches up.
        try:
            from cps.search_meilisearch import get_embedding_coverage
            cov = get_embedding_coverage()
            if cov and cov.get('total', 0) > 0:
                embedded = cov.get('embedded', 0)
                total_docs = cov.get('total', 0)
                if embedded < total_docs:
                    self.log.warning(
                        "Meilisearch embedding coverage incomplete: %d/%d documents embedded. "
                        "Books without vectors will not appear in semantic search. "
                        "Re-run reindex once the embedder has caught up, or check embedder config.",
                        embedded, total_docs,
                    )
                else:
                    self.log.info("Meilisearch embedding coverage: %d/%d complete.", embedded, total_docs)
        except Exception as ex:
            self.log.debug("Could not check embedding coverage: %s", ex)

        self._handleSuccess()
