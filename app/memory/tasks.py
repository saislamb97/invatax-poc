# memory/tasks.py
from __future__ import annotations

import os
import datetime
import logging
import hashlib
from pathlib import Path
from typing import List, Dict, Any, Optional

from celery import shared_task
from django.conf import settings
from elasticsearch_dsl.connections import connections
from elasticsearch.helpers import bulk

from langchain_openai import OpenAIEmbeddings

from core.selectors import get_llm_config

from .models import Knowledge, Chat
from .documents import KnowledgeDocument, ChatDocument
from .extract import extract_text, detect_mime
from .structure import build_chunks

log = logging.getLogger(__name__)

# -------------------------------------------------------------------
# Embeddings (OpenAI via langchain_openai), resilient
# -------------------------------------------------------------------
try:
    _cfg = get_llm_config()
    _EMBED_MODEL = _cfg.embed_model if _cfg else os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small")
    _EMBED_DIMS  = _cfg.embed_dims if (_cfg and getattr(_cfg, "embed_dims", None)) else int(os.getenv("OPENAI_EMBED_DIMS", "1536"))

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


# -------------------------------------------------------------------
# ES config helpers (engine ESConfig with settings/env fallbacks)
# -------------------------------------------------------------------
def _es():
    """Return (and lazily configure) the default ES client."""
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
def _es_config() -> Dict[str, Any]:
    """
    Snapshot of ES runtime config strictly from Django settings (no DB/env).
    Supports both `index_knowledge_chunks` and `index_chunks`.
    """
    return {
        "index_chunks": getattr(settings, "ES_INDEX_KNOWLEDGE_CHUNKS", "knowledge_chunks"),
        "shards": int(getattr(settings, "ES_SHARDS", 1)),
        "replicas": int(getattr(settings, "ES_REPLICAS", 0)),
        "timeout": int(getattr(settings, "ES_REQUEST_TIMEOUT", 20)),
    }

def _chunk_mapping(dims: int, shards: int, replicas: int) -> Dict[str, Any]:
    """Build chunk index mapping using current embedding dims + ES topology."""
    return {
        "settings": {
            "number_of_shards": shards,
            "number_of_replicas": replicas,
        },
        "mappings": {
            "properties": {
                "chunk_id":     {"type": "keyword"},
                "knowledge_id": {"type": "integer"},
                "version":      {"type": "integer"},
                "title":        {"type": "text"},
                "content":      {"type": "text"},
                "meta":         {"type": "object", "enabled": True},
                "tenant":       {
                    "properties": {
                        "user_id":  {"type": "integer"},
                        "agent_id": {"type": "integer"},
                    }
                },
                "bot_id":       {"type": "keyword"},
                "created_at":   {"type": "date"},
                "embedding":    {
                    "type": "dense_vector",
                    "dims": dims,
                    "index": True,
                    "similarity": "cosine",
                },
            }
        },
    }

def _ensure_chunk_index(es, index_name: str, shards: int, replicas: int):
    try:
        if not es.indices.exists(index=index_name):
            body = _chunk_mapping(_EMBED_DIMS, shards, replicas)
            es.indices.create(index=index_name, body=body)
    except Exception:
        log.exception("[chunks] ensure index failed")


# -------------------------------------------------------------------
# Meta sync helpers (DB -> ES documents)
# -------------------------------------------------------------------
def _sync_knowledge_meta_now(knowledge_id: int) -> None:
    """Best-effort enqueue of ES sync for Knowledge."""
    try:
        task_sync_knowledge_meta.delay(knowledge_id)
    except Exception:
        log.debug("enqueue knowledge meta sync failed (id=%s)", knowledge_id, exc_info=True)

def _notify_success(user_id: int, title: str, chunks: int) -> None:
    try:
        from notify.producers import emit
        emit(
            user_id=user_id,
            event="memory.chunks_indexed",
            title="Knowledge indexed",
            body=f"{chunks} chunks built for “{title}”",
            level="success",
            channels=["dashboard"],
        )
    except Exception:
        log.debug("success emit failed", exc_info=True)

def _notify_failure(user_id: int, title: str, body_extra: Optional[str] = None) -> None:
    try:
        from notify.producers import emit
        msg = f"“{title}” could not be indexed"
        if body_extra:
            msg = f"{msg}: {body_extra}"
        emit(
            user_id=user_id,
            event="memory.index_failed",
            title="Indexing failed",
            body=msg,
            level="error",
            channels=["dashboard", "email"],
        )
    except Exception:
        log.debug("failure emit failed", exc_info=True)


@shared_task
def task_sync_knowledge_meta(knowledge_id: int, delete: bool = False) -> None:
    try:
        if delete:
            try:
                KnowledgeDocument().get(id=knowledge_id).delete(ignore=404)
            except Exception:
                pass
            return

        qs = Knowledge.objects.filter(pk=knowledge_id)
        if qs.exists():
            KnowledgeDocument().update(qs)
    except Exception:
        log.exception("[meta] knowledge sync failed id=%s", knowledge_id)

@shared_task
def task_sync_chat_meta(chat_id: int, delete: bool = False) -> None:
    try:
        if delete:
            try:
                ChatDocument().get(id=chat_id).delete(ignore=404)
            except Exception:
                pass
            return

        qs = Chat.objects.filter(pk=chat_id)
        if qs.exists():
            ChatDocument().update(qs)
    except Exception:
        log.exception("[meta] chat sync failed id=%s", chat_id)


# -------------------------------------------------------------------
# Generic chunk field updater (no re-embedding)
# -------------------------------------------------------------------
@shared_task
def task_update_chunk_fields(knowledge_id: int, fields: Dict[str, Any]) -> None:
    """
    Update selected fields across all chunks for the current version.
    Example fields: {"meta": {...}}, {"title": "..."} or both.
    """
    k = Knowledge.objects.filter(pk=knowledge_id).only("id", "meta").first()
    if not k:
        return
    es = _es()
    if not es:
        return

    esrt = _es_config()
    IDX_CHUNKS = esrt["index_chunks"]
    meta = dict(k.meta or {})
    version = int(meta.get("version", 0))

    if not fields:
        return

    # Build painless script dynamically for provided fields
    script_lines = []
    params: Dict[str, Any] = {}
    if "meta" in fields:
        script_lines.append("ctx._source.meta = params.meta;")
        params["meta"] = fields["meta"]
    if "title" in fields:
        script_lines.append("ctx._source.title = params.title;")
        params["title"] = fields["title"]

    if not script_lines:
        return

    try:
        es.update_by_query(
            index=IDX_CHUNKS,
            body={
                "script": {
                    "source": " ".join(script_lines),
                    "lang": "painless",
                    "params": params,
                },
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"knowledge_id": knowledge_id}},
                            {"term": {"version": version}},
                        ]
                    }
                },
            },
            conflicts="proceed",
            refresh=True,
            request_timeout=esrt["timeout"],
        )
    except Exception:
        log.exception("[chunks] update_by_query fields sync failed (knowledge_id=%s)", knowledge_id)


# -------------------------------------------------------------------
# Chunk (re)build with atomic version swap
# -------------------------------------------------------------------
@shared_task(bind=True, max_retries=2, acks_late=True)
def task_rebuild_chunks(self, knowledge_id: int) -> None:
    k = (
        Knowledge.objects.filter(pk=knowledge_id)
        .select_related("agent")
        .first()
    )
    if not k or not k.file:
        return

    # Set processing (use update() to avoid signal loops)
    Knowledge.objects.filter(pk=k.pk).update(status="processing")

    es = _es()
    if not es:
        Knowledge.objects.filter(pk=k.pk).update(
            status="failed",
            meta={**(k.meta or {}), "error": "elasticsearch_unavailable"},
        )
        _sync_knowledge_meta_now(k.pk)
        _notify_failure(k.user_id, k.title or (k.file.name if k.file else f"Knowledge#{k.pk}"), "Elasticsearch unavailable")
        return {"error": "elasticsearch_unavailable"}

    esrt = _es_config()
    IDX_CHUNKS = esrt["index_chunks"]
    _ensure_chunk_index(es, IDX_CHUNKS, esrt["shards"], esrt["replicas"])

    current_ver = int((k.meta or {}).get("version", 0))
    next_ver = current_ver + 1

    path = k.file.path
    p = Path(path)

    # normalize metadata first
    if not k.mime_type:
        try:
            k.mime_type = detect_mime(path)
            Knowledge.objects.filter(pk=k.pk).update(mime_type=k.mime_type)
        except Exception:
            k.mime_type = k.mime_type or "application/octet-stream"

    title = k.title or p.name

    # ---- Extract full text once (for both BM25 content + chunking) ----
    try:
        full_text = extract_text(path, k.mime_type)
    except Exception:
        full_text = ""

    if not full_text.strip():
        Knowledge.objects.filter(pk=k.pk).update(
            status="failed",
            title=title,
            mime_type=k.mime_type,
            meta={**(k.meta or {}), "error": "empty_content"},
        )
        _sync_knowledge_meta_now(k.pk)
        _notify_failure(k.user_id, title, "empty content")
        return

    # Base/meta carried forward
    base_meta = dict(k.meta or {})

    # Extra, useful meta (file stats + identity + status)
    def _sha256(file_path: str) -> Optional[str]:
        try:
            h = hashlib.sha256()
            with open(file_path, "rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            return h.hexdigest()
        except Exception:
            return None

    file_size = None
    try:
        file_size = p.stat().st_size
    except Exception:
        pass

    now_iso = datetime.datetime.utcnow().isoformat() + "Z"
    bot = str(k.agent.bot_id) if k.agent and k.agent.bot_id else None

    # Store full text + refresh DB meta (without syncing to ES yet)
    Knowledge.objects.filter(pk=k.pk).update(
        title=title,
        mime_type=k.mime_type,
        content=full_text,  # store full text in DB for BM25/QA fallback
        meta=base_meta,
    )
    _sync_knowledge_meta_now(k.pk)

    # ---- Structure → chunks ----
    parts = build_chunks(full_text, doc_title=title, max_len=300, overlap=120)
    if not parts:
        Knowledge.objects.filter(pk=k.pk).update(
            status="failed",
            meta={**base_meta, "error": "no_chunks"},
        )
        _sync_knowledge_meta_now(k.pk)
        _notify_failure(k.user_id, title, "no chunks produced")
        return

    # Build final_meta BEFORE indexing chunks so chunks carry it too
    final_meta: Dict[str, Any] = {
        **base_meta,
        "version": next_ver,
        "chunks": len(parts),
        "status": "indexed",
        "title": title,
        "file_name": p.name,
        "file_ext": (p.suffix.lower().lstrip(".") if p.suffix else ""),
        "mime_type": k.mime_type,
        "file_size_bytes": file_size,
        "file_sha256": _sha256(path),
        "bot_id": bot,
        "ingested_at": now_iso,
        "source": "upload",
    }

    actions = []
    for i, c in enumerate(parts):
        cid = f"{k.pk}:v{next_ver}:{i:06d}"
        content = c.get("content") or ""

        actions.append(
            {
                "_op_type": "index",
                "_index": IDX_CHUNKS,
                "_id": cid,
                "_source": {
                    "chunk_id": cid,
                    "knowledge_id": k.pk,
                    "version": next_ver,
                    "title": c.get("title") or title,
                    "content": content,
                    "meta": final_meta,  # important: chunks carry final meta
                    "tenant": {
                        "user_id": k.user_id,
                        "agent_id": k.agent_id or 0,
                    },
                    "bot_id": bot,
                    "created_at": now_iso,
                    "embedding": _embed(content),
                },
            }
        )

    try:
        bulk(
            es,
            actions,
            request_timeout=esrt["timeout"],
        )
    except Exception:
        log.exception("[chunks] bulk index failed (knowledge_id=%s)", k.pk)
        Knowledge.objects.filter(pk=k.pk).update(
            status="failed",
            meta={**final_meta, "status": "failed", "error": "bulk_index_failed"},
        )
        _sync_knowledge_meta_now(k.pk)
        _notify_failure(k.user_id, title, "bulk index failed")
        return

    # ---- Delete old version (best-effort) ----
    try:
        if current_ver > 0:
            es.delete_by_query(
                index=IDX_CHUNKS,
                body={
                    "query": {
                        "bool": {
                            "must": [
                                {"term": {"knowledge_id": k.pk}},
                                {"term": {"version": current_ver}},
                            ]
                        }
                    }
                },
                refresh=True,
                conflicts="proceed",
                request_timeout=esrt["timeout"],
            )
    except Exception:
        log.debug("old-version delete failed (likely first build)", exc_info=True)

    # Finalize status/meta in DB, then sync ES ONCE so meta/status are fresh.
    Knowledge.objects.filter(pk=k.pk).update(status="indexed", meta=final_meta)
    _sync_knowledge_meta_now(k.pk)

    _notify_success(k.user_id, title, len(parts))
