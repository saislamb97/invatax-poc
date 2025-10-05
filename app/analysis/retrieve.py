# analysis/retrieve.py
from __future__ import annotations

from typing import Any, Dict, List, Optional
import logging

from django.conf import settings
from elasticsearch_dsl.connections import connections

log = logging.getLogger(__name__)


def _es():
    """Get or bootstrap the default ES connection."""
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


def es_config() -> dict:
    return {
        "index": getattr(settings, "ES_INDEX_ANALYSIS_HISTORY", "analysis_history"),
        "timeout": int(getattr(settings, "ES_REQUEST_TIMEOUT", 20)),
    }


def _tenant(user_id: int) -> Dict[str, Any]:
    return {"term": {"tenant.user_id": user_id}}


def search_history(
    *,
    user_id: int,
    session_id: Optional[int] = None,
    query: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """
    Search analysis histories in ES scoped by tenant and optional session.

    Filters:
      - tenant.user_id = user_id (required)
      - session_id = <id> (optional)

    If `query` is provided, performs a multi_match over question^2 and answer.

    Returns newest-first list of dicts:
      {
        id, user_id, session_id,
        question, answer, meta, created_at,
        score
      }
    """
    es = _es()
    cfg = es_config()
    index = cfg["index"]
    timeout = cfg["timeout"]

    # Clamp limit to a sane range
    try:
        limit = max(1, min(int(limit), 500))
    except Exception:
        limit = 100

    filters: List[Dict[str, Any]] = [_tenant(user_id)]
    if session_id is not None:
        filters.append({"term": {"session_id": int(session_id)}})

    must: List[Dict[str, Any]] = (
        [{"multi_match": {"query": query, "fields": ["question^2", "answer"]}}]
        if query else [{"match_all": {}}]
    )

    try:
        res = es.search(
            index=index,
            body={
                "query": {"bool": {"filter": filters, "must": must}},
                "sort": [{"created_at": {"order": "desc"}}],
                "size": limit,
            },
            request_timeout=timeout,
        )

        out: List[Dict[str, Any]] = []
        for h in res.get("hits", {}).get("hits", []):
            s = h.get("_source", {}) or {}
            tenant = s.get("tenant") or {}
            uid = tenant.get("user_id")
            try:
                uid = int(uid) if uid is not None else None
            except Exception:
                pass

            sid = s.get("session_id")
            try:
                sid = int(sid) if sid is not None else None
            except Exception:
                pass

            out.append({
                "id":         h.get("id"),
                "user_id":    uid,
                "session_id": sid,
                "question":   (s.get("question") or "")[:],
                "answer":     (s.get("answer") or "")[:],
                "meta":       s.get("meta", {}) or {},
                "created_at": s.get("created_at"),
                "score":      float(h.get("_score", 0.0) or 0.0),
            })

        return out

    except Exception:
        log.exception("[analysis/retrieve] search_history failed")
        return []
