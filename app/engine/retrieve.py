# engine/retrieve.py
from __future__ import annotations

import os
import time
import logging
from typing import Any, Dict, List, Optional

from django.conf import settings
from elasticsearch_dsl.connections import connections
from langchain_openai import OpenAIEmbeddings

from core.selectors import get_llm_config
from engine.selectors import get_retrieve_config

log = logging.getLogger(__name__)

# ==============================
# ES connection helper
# ==============================
def _es():
    try:
        return connections.get_connection("default")
    except Exception:
        cfg = getattr(settings, "ELASTICSEARCH_DSL", None)
        if isinstance(cfg, dict) and "default" in cfg:
            connections.configure(**cfg)
            return connections.get_connection("default")
        raise RuntimeError(
            "Elasticsearch 'default' connection is not configured. "
            "Set ELASTICSEARCH_DSL in settings.py or register it at startup."
        )

# ==============================
# ES config resolver (settings/env only, no DB)
# ==============================
def es_config() -> dict:
    return {
        "idx_chunks": getattr(settings, "ES_INDEX_KNOWLEDGE_CHUNKS", "knowledge_chunks"),
        "idx_chat": getattr(settings, "ES_INDEX_CHAT", "chat_history"),
        "timeout": int(getattr(settings, "ES_REQUEST_TIMEOUT", 20)),
    }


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
    log.info("[RETRIEVE] Rerank enabled: %s (source=%s)", enabled, "model" if hasattr(rc, "rerank_enabled") else "settings")
    return enabled

# ==============================
# Small helpers
# ==============================
def _tenant_filter(user_id: int, agent_id: Optional[int]) -> List[Dict[str, Any]]:
    return [
        {"term": {"tenant.user_id": user_id}},
        {"term": {"tenant.agent_id": (agent_id or 0)}},
    ]

def _minmax(xs: List[float]) -> List[float]:
    if not xs:
        return xs
    lo, hi = min(xs), max(xs)
    if hi - lo < 1e-9:
        return [0.0] * len(xs)
    return [(x - lo) / (hi - lo) for x in xs]

# ==============================
# Embeddings (resilient)
# ==============================
try:
    _cfg = get_llm_config()
    _EMBED_MODEL = _cfg.embed_model if _cfg else os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small")
    _EMBED_DIMS  = _cfg.embed_dims  if (_cfg and _cfg.embed_dims) else int(os.getenv("OPENAI_EMBED_DIMS", "1536"))

    _emb = OpenAIEmbeddings(model=_EMBED_MODEL)

    def _embed(q: str) -> List[float]:
        try:
            return _emb.embed_query(q or "")
        except Exception:
            return [0.0] * _EMBED_DIMS

except Exception:
    _EMBED_DIMS = int(os.getenv("OPENAI_EMBED_DIMS", "1536"))
    def _embed(q: str) -> List[float]:
        return [0.0] * _EMBED_DIMS

# ==============================
# Cross-encoder reranker (lazy, respects on/off)
# ==============================
_CE = None
_CE_NAME = None

def _get_cross_encoder():
    """Load CrossEncoder only when rerank is enabled; reuse if model unchanged."""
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
            _CE = False
            _CE_NAME = model_name
    return _CE if _CE is not False else None

def _rerank(query: str, docs: List[str]) -> List[float]:
    ce = _get_cross_encoder()
    if not ce or not docs:
        return [0.0] * len(docs)
    pairs = [(query, d) for d in docs]
    try:
        scores = ce.predict(pairs)  # type: ignore[attr-defined]
        return [float(s) for s in scores]
    except Exception:
        return [0.0] * len(docs)

# ==============================
# 1) Knowledge search (BM25 + ANN → hybrid → optional CE rerank)
# ==============================
def search_knowledge(
    query: str,
    user_id: int,
    agent_id: Optional[int],
    *,
    bot_id: Optional[str] = None,
    top_n: int = 0,
) -> List[Dict[str, Any]]:
    
    es = _es()
    if not es:
        return []

    # Resolve tunables
    bm25_cands = _bm25_candidates()
    knn_k = _knn_k()
    knn_nc = _knn_num_candidates()
    alpha = _hybrid_alpha()
    rerank_k = _rerank_top_k()
    final_n = top_n or _final_top_n_default()
    try:
        final_n = max(1, min(int(final_n), 100))
    except Exception:
        final_n = _final_top_n_default()

    cfg = es_config()
    idx_chunks = cfg["idx_chunks"]
    timeout    = cfg["timeout"]


    filters = _tenant_filter(user_id, agent_id)
    if bot_id:
        filters.append({"term": {"bot_id": bot_id}})

    # ---- BM25 ----
    bm25_hits: List[Dict[str, Any]] = []
    try:
        res = es.search(
            index=idx_chunks,
            body={
                "query": {
                    "bool": {
                        "must": [{
                            "multi_match": {
                                "query": query,
                                "fields": ["title^2", "content"],
                            }
                        }],
                        "filter": filters,
                    }
                },
                "size": bm25_cands,
            },
            request_timeout=timeout,
        )
        bm25_hits = [
            {"_id": h["_id"], "_score": float(h.get("_score", 0.0)), **h["_source"]}
            for h in res.get("hits", {}).get("hits", [])
        ]
    except Exception:
        log.debug("[search_knowledge] BM25 search failed", exc_info=True)

    # ---- ANN / semantic ----
    sem_hits: List[Dict[str, Any]] = []
    vec = _embed(query)
    try:
        res = es.search(
            index=idx_chunks,
            body={
                "knn": {
                    "field": "embedding",
                    "query_vector": vec,
                    "k": knn_k,
                    "num_candidates": knn_nc,
                },
                "query": {"bool": {"filter": filters}},
                "size": knn_k,
            },
            request_timeout=timeout,
        )
        sem_hits = [
            {"_id": h["_id"], "_score": float(h.get("_score", 0.0)), **h["_source"]}
            for h in res.get("hits", {}).get("hits", [])
        ]
    except Exception:
        # Fallback: script_score cosine (older clusters)
        try:
            res = es.search(
                index=idx_chunks,
                body={
                    "query": {
                        "bool": {
                            "filter": filters,
                            "must": {
                                "script_score": {
                                    "query": {"match_all": {}},
                                    "script": {
                                        "source": "cosineSimilarity(params.q,'embedding') + 1.0",
                                        "params": {"q": vec},
                                    },
                                }
                            },
                        }
                    },
                    "size": knn_k,
                },
                request_timeout=timeout,
            )
            sem_hits = [
                {"_id": h["_id"], "_score": float(h.get("_score", 0.0)), **h["_source"]}
                for h in res.get("hits", {}).get("hits", [])
            ]
        except Exception:
            log.debug("[search_knowledge] ANN fallback failed", exc_info=True)

    # ---- Hybrid fuse ----
    pool: Dict[str, Dict[str, Any]] = {}
    for h in bm25_hits:
        pool[h["_id"]] = {"doc": h, "bm25": h["_score"], "sem": 0.0}
    for h in sem_hits:
        pool.setdefault(h["_id"], {"doc": h, "bm25": 0.0, "sem": 0.0})
        pool[h["_id"]]["doc"] = h
        pool[h["_id"]]["sem"] = h["_score"]

    if not pool:
        return []

    items = list(pool.values())
    b = _minmax([x["bm25"] for x in items])
    s = _minmax([x["sem"] for x in items])
    for i, it in enumerate(items):
        it["hybrid"] = (1.0 - alpha) * b[i] + alpha * s[i]
    items.sort(key=lambda x: x["hybrid"], reverse=True)

    fused = [x["doc"] | {"_bm25": x["bm25"], "_sem": x["sem"], "_hybrid": x["hybrid"]} for x in items]

    # ---- Optional Cross-encoder rerank ----
    if _rerank_enabled():
        cand = fused[: min(rerank_k, len(fused))]
        rerank_scores = _rerank(query, [d.get("content", "") for d in cand])
        for d, sc in zip(cand, rerank_scores):
            d["_rerank"] = sc
        cand.sort(key=lambda x: x.get("_rerank", 0.0), reverse=True)
        final = cand[:final_n]
    else:
        # Skip CE: just take hybrid top-N
        final = fused[:final_n]
        for d in final:
            # keep schema stable; mark no rerank score
            d.setdefault("_rerank", None)

    out: List[Dict[str, Any]] = []
    for rank, d in enumerate(final, start=1):
        out.append({
            "id": d.get("_id"),
            "knowledge_id": d.get("knowledge_id"),
            "version": d.get("version"),
            "title": d.get("title"),
            "content": d.get("content", ""),
            "meta": d.get("meta", {}),
            "bot_id": d.get("bot_id"),
            "created_at": d.get("created_at"),
            "scores": {
                "bm25": d.get("_bm25"),
                "semantic": d.get("_sem"),
                "hybrid": d.get("_hybrid"),
                "rerank": d.get("_rerank"),
            },
            "rank": rank,
        })
    return out

# ==============================
# 2) Chat search (ES-only)
# ==============================
def search_chats(
    query: Optional[str],
    user_id: int,
    agent_id: Optional[int] = None,
    *,
    visitor_id: Optional[str] = None,
    bot_id: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """
    ES-only search over chats:
      - Full-text over query/answer if `query` provided
      - Optional exact visitor_id, optional bot_id
      - Sorted by created_at desc (and by _score first when query is present)
    Returns: [{id, created_at, visitor_id, query, answer, meta, score}]
    """
    es = _es()
    if not es:
        log.warning("[search_chats] elasticsearch unavailable")
        return []

    try:
        limit = max(1, min(int(limit), 500))
    except Exception:
        limit = 100

    cfg = es_config()
    idx_chat   = cfg["idx_chat"]
    timeout    = cfg["timeout"]

    filters = _tenant_filter(user_id, agent_id)
    if bot_id:
        filters.append({"term": {"bot_id": bot_id}})
    if visitor_id:
        filters.append({"term": {"visitor_id": visitor_id}})

    must: List[Dict[str, Any]] = []
    if query:
        must.append({"multi_match": {"query": query, "fields": ["query^2", "answer"]}})
    if not must:
        must.append({"match_all": {}})

    sort_clause: List[Dict[str, Any]] = [{"created_at": {"order": "desc"}}]
    if query:
        sort_clause.insert(0, {"_score": {"order": "desc"}})

    try:
        t0 = time.monotonic()
        res = es.search(
            index=idx_chat,
            body={
                "query": {"bool": {"filter": filters, "must": must}},
                "track_scores": bool(query),
                "sort": sort_clause,
                "size": limit,
            },
            request_timeout=timeout,
        )
        hits = res.get("hits", {}).get("hits", []) or []
        out: List[Dict[str, Any]] = []
        for h in hits:
            s = h.get("_source", {}) or {}
            raw_score = h.get("_score")
            try:
                score = float(raw_score) if raw_score is not None else 0.0
            except (TypeError, ValueError):
                score = 0.0

            out.append({
                "id": h.get("_id"),
                "created_at": s.get("created_at"),
                "visitor_id": s.get("visitor_id", ""),
                "query": s.get("query", ""),
                "answer": s.get("answer", ""),
                "meta": s.get("meta", {}),
                "score": score,
            })

        dur_ms = (time.monotonic() - t0) * 1000.0
        log.info(
            "[search_chats] query=%r user=%s agent=%s visitor=%s bot_id=%s -> %d results in %.1fms",
            query, user_id, agent_id, visitor_id, bot_id, len(out), dur_ms
        )
        log.debug("[search_chats] results: %s", out)
        return out
    except Exception:
        log.exception("[search_chats] search failed")
        return []
