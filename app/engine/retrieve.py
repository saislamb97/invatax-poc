# engine/retrieve.py
from __future__ import annotations

import os
import logging
from typing import Any, Dict, List, Optional

from django.conf import settings
from elasticsearch_dsl.connections import connections
from langchain_openai import OpenAIEmbeddings

from core.selectors import get_llm_config
from core.selectors import get_retrieve_config

log = logging.getLogger(__name__)

# ==========================================================
# Elasticsearch connection & config
# ==========================================================
def _es():
    """Return the default Elasticsearch connection, configuring if needed."""
    try:
        return connections.get_connection("default")
    except Exception:
        cfg = getattr(settings, "ELASTICSEARCH_DSL", None)
        if isinstance(cfg, dict) and "default" in cfg:
            connections.configure(**cfg)
            return connections.get_connection("default")
        raise RuntimeError("Elasticsearch 'default' connection not configured.")


def es_config() -> dict:
    """Return unified ES configuration from Django settings."""
    return {
        "idx_knowledge": getattr(settings, "ES_INDEX_KNOWLEDGE_META", "knowledge_docs"),
        "idx_chunks": getattr(settings, "ES_INDEX_KNOWLEDGE_CHUNKS", "knowledge_chunks"),
        "idx_chat": getattr(settings, "ES_INDEX_CHAT", "chat_history"),
        "timeout": int(getattr(settings, "ES_REQUEST_TIMEOUT", 20)),
    }

# ==========================================================
# Retrieval tunables (configurable via settings or DB)
# ==========================================================
def _bm25_candidates() -> int:
    rc = get_retrieve_config()
    return int(getattr(rc, "bm25_candidates", getattr(settings, "BM25_CANDIDATES", 50)))

def _knn_k() -> int:
    rc = get_retrieve_config()
    return int(getattr(rc, "knn_k", getattr(settings, "KNN_K", 80)))

def _knn_num_candidates() -> int:
    rc = get_retrieve_config()
    return int(getattr(rc, "knn_num_candidates", getattr(settings, "KNN_NUM_CANDIDATES", 256)))

def _hybrid_alpha() -> float:
    rc = get_retrieve_config()
    return float(getattr(rc, "hybrid_alpha", getattr(settings, "HYBRID_ALPHA", 0.55)))

def _rerank_top_k() -> int:
    rc = get_retrieve_config()
    return int(getattr(rc, "rerank_top_k", getattr(settings, "RERANK_TOP_K", 50)))

def _final_top_n_default() -> int:
    rc = get_retrieve_config()
    return int(getattr(rc, "final_top_n", getattr(settings, "FINAL_TOP_N", 12)))

def _rerank_model_name() -> str:
    rc = get_retrieve_config()
    return str(getattr(rc, "rerank_model", getattr(settings, "RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")))

def _rerank_enabled() -> bool:
    rc = get_retrieve_config()
    val = getattr(rc, "rerank_enabled", getattr(settings, "RERANK_ENABLED", True))
    enabled = bool(val)
    log.debug("[RETRIEVE] Rerank enabled: %s", enabled)
    return enabled

# ==========================================================
# Utilities
# ==========================================================
def _minmax(xs: List[float]) -> List[float]:
    """Normalize list of floats to 0–1 range."""
    if not xs:
        return xs
    lo, hi = min(xs), max(xs)
    if abs(hi - lo) < 1e-9:
        return [0.0] * len(xs)
    return [(x - lo) / (hi - lo) for x in xs]

# ==========================================================
# Embedding setup
# ==========================================================
try:
    _cfg = get_llm_config()
    _EMBED_MODEL = _cfg.embed_model if _cfg else os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small")
    _EMBED_DIMS = _cfg.embed_dims if (_cfg and _cfg.embed_dims) else int(os.getenv("OPENAI_EMBED_DIMS", "1536"))
    _emb = OpenAIEmbeddings(model=_EMBED_MODEL)

    def _embed(q: str) -> List[float]:
        try:
            return _emb.embed_query(q or "")
        except Exception:
            log.debug("[_embed] embedding failed", exc_info=True)
            return [0.0] * _EMBED_DIMS
except Exception:
    _EMBED_DIMS = int(os.getenv("OPENAI_EMBED_DIMS", "1536"))
    log.warning("[retrieve] Embedding model unavailable; fallback to zero vectors")

    def _embed(q: str) -> List[float]:
        return [0.0] * _EMBED_DIMS

# ==========================================================
# Cross-encoder reranker
# ==========================================================
_CE = None
_CE_NAME = None

def _get_cross_encoder():
    """Lazily load CrossEncoder model if reranking is enabled."""
    if not _rerank_enabled():
        return None
    global _CE, _CE_NAME
    model_name = _rerank_model_name()
    if _CE is None or _CE_NAME != model_name:
        try:
            from sentence_transformers import CrossEncoder
            _CE = CrossEncoder(model_name)
            _CE_NAME = model_name
        except Exception:
            log.warning("[reranker] Failed to load %s", model_name)
            _CE = False
            _CE_NAME = model_name
    return _CE if _CE is not False else None

def _rerank(query: str, docs: List[str]) -> List[float]:
    """Compute rerank scores for (query, doc) pairs."""
    ce = _get_cross_encoder()
    if not ce or not docs:
        return [0.0] * len(docs)
    pairs = [(query, d) for d in docs]
    try:
        scores = ce.predict(pairs)  # type: ignore
        return [float(s) for s in scores]
    except Exception:
        log.debug("[rerank] CrossEncoder prediction failed", exc_info=True)
        return [0.0] * len(docs)

# ==========================================================
# 1) Hybrid knowledge search by agent_id
# ==========================================================
def search_knowledge(
    query: str,
    agent_id: int,
    *,
    top_n: int = 0,
) -> List[Dict[str, Any]]:
    """
    Retrieve relevant knowledge chunks for a given agent_id using hybrid BM25 + ANN + optional rerank.
    Returns: [{chunk_id, knowledge_id, title, content, meta, scores, rank}]
    """
    es = _es()
    if not es:
        return []

    cfg = es_config()
    idx_chunks, timeout = cfg["idx_chunks"], cfg["timeout"]

    bm25_cands = _bm25_candidates()
    knn_k = _knn_k()
    knn_nc = _knn_num_candidates()
    alpha = _hybrid_alpha()
    rerank_k = _rerank_top_k()
    final_n = top_n or _final_top_n_default()

    filters = [{"term": {"agent_id": agent_id}}]
    bm25_hits, sem_hits = [], []

    # --- BM25 search ---
    try:
        res = es.search(
            index=idx_chunks,
            body={
                "query": {"bool": {"must": [{"multi_match": {"query": query, "fields": ["title^2", "content"]}}], "filter": filters}},
                "size": bm25_cands,
            },
            request_timeout=timeout,
        )
        bm25_hits = [{"_id": h["_id"], "_score": float(h.get("_score", 0.0)), **h["_source"]}
                     for h in res.get("hits", {}).get("hits", [])]
    except Exception:
        log.debug("[search_knowledge] BM25 failed", exc_info=True)

    # --- ANN search ---
    vec = _embed(query)
    try:
        res = es.search(
            index=idx_chunks,
            body={
                "knn": {"field": "embedding", "query_vector": vec, "k": knn_k, "num_candidates": knn_nc},
                "query": {"bool": {"filter": filters}},
                "size": knn_k,
            },
            request_timeout=timeout,
        )
        sem_hits = [{"_id": h["_id"], "_score": float(h.get("_score", 0.0)), **h["_source"]}
                    for h in res.get("hits", {}).get("hits", [])]
    except Exception:
        log.debug("[search_knowledge] ANN failed", exc_info=True)

    if not (bm25_hits or sem_hits):
        return []

    # --- Hybrid merge ---
    pool: Dict[str, Dict[str, Any]] = {}
    for h in bm25_hits:
        pool[h["_id"]] = {"doc": h, "bm25": h["_score"], "sem": 0.0}
    for h in sem_hits:
        pool.setdefault(h["_id"], {"doc": h, "bm25": 0.0, "sem": 0.0})
        pool[h["_id"]]["sem"] = h["_score"]

    items = list(pool.values())
    b = _minmax([x["bm25"] for x in items])
    s = _minmax([x["sem"] for x in items])
    for i, it in enumerate(items):
        it["hybrid"] = (1 - alpha) * b[i] + alpha * s[i]
    items.sort(key=lambda x: x["hybrid"], reverse=True)

    fused = [x["doc"] | {"_bm25": x["bm25"], "_sem": x["sem"], "_hybrid": x["hybrid"]} for x in items]

    # --- Optional rerank ---
    final_docs = fused
    if _rerank_enabled():
        candidates = fused[: min(rerank_k, len(fused))]
        scores = _rerank(query, [d.get("content", "") for d in candidates])
        for d, sc in zip(candidates, scores):
            d["_rerank"] = sc
        candidates.sort(key=lambda x: x["_rerank"], reverse=True)
        final_docs = candidates[:final_n]
    else:
        final_docs = fused[:final_n]
        for d in final_docs:
            d["_rerank"] = None

    # --- Final output ---
    return [
        {
            "chunk_id": d.get("chunk_id"),
            "knowledge_id": d.get("knowledge_id"),
            "title": d.get("title"),
            "content": d.get("content", ""),
            "meta": d.get("meta", {}),
            "created_at": d.get("created_at"),
            "scores": {
                "bm25": d.get("_bm25"),
                "semantic": d.get("_sem"),
                "hybrid": d.get("_hybrid"),
                "rerank": d.get("_rerank"),
            },
            "rank": i + 1,
        }
        for i, d in enumerate(final_docs)
    ]

# ==========================================================
# 2) Chat search by visitor_id (thread_id)
# ==========================================================
def search_chats(
    query: str,
    visitor_id: str,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """
    Retrieve chats for a given visitor_id (thread_id), optionally filtered by query text.
    Matches across both `query` and `answer` (boosting `query`).
    """
    es = _es()
    if not es:
        log.warning("[search_chats] Elasticsearch unavailable")
        return []

    cfg = es_config()
    idx_chat, timeout = cfg["idx_chat"], cfg["timeout"]

    filters = [{"term": {"visitor_id": visitor_id}}]

    # Search both fields; prefer query a bit
    must: List[Dict[str, Any]] = [{
        "multi_match": {
            "query": query,
            "fields": ["query^2", "answer"],
        }
    }]

    sort_clause: List[Dict[str, Any]] = [{"_score": {"order": "desc"}}, {"created_at": {"order": "desc"}}]

    try:
        res = es.search(
            index=idx_chat,
            body={
                "query": {"bool": {"filter": filters, "must": must}},
                "track_scores": bool(query),
                "sort": sort_clause,
                "size": min(max(limit, 1), 500),
            },
            request_timeout=timeout,
        )
        hits = res.get("hits", {}).get("hits", [])
        out: List[Dict[str, Any]] = []
        for h in hits:
            s = h.get("_source")
            if not s:
                continue
            out.append({
                "id": h.get("_id"),
                "visitor_id": s.get("visitor_id"),
                "query": s.get("query", ""),
                "answer": s.get("answer", ""),

                # Don't include these two
                # "citations": s.get("citations", []), 
                # "meta": s.get("meta", {}),

                "created_at": s.get("created_at"),
                # "score": float(h.get("_score") or 0.0),
            })
        return out
    except Exception:
        log.exception("[search_chats] search failed")
        return []

