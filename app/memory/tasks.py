from __future__ import annotations
import os, logging, hashlib, tempfile, contextlib
from datetime import timedelta
from pathlib import Path
from typing import Generator, List, Dict, Any, Optional

from celery import shared_task
from django.conf import settings
from django.utils import timezone
from django.core.cache import cache
from django.db.models import Count
from django.db.models.fields.files import FieldFile
from django.db.utils import IntegrityError, OperationalError, DatabaseError
from elasticsearch_dsl.connections import connections
from elasticsearch.helpers import bulk
from langchain_openai import OpenAIEmbeddings
from django.db import transaction
from core.selectors import get_llm_config
from .models import Knowledge, Chat, Visitor, Document, _clean_json, _strip_ctrl
from .documents import KnowledgeDocument, ChatDocument
from .extract import extract_text, detect_mime
from .structure import build_chunks
from django.db.models import Count

log = logging.getLogger(__name__)

# -------------------------------------------------------------------
# Embedding setup (OpenAI) with safe fallback
# -------------------------------------------------------------------
try:
    _cfg = get_llm_config()
    _EMBED_MODEL = _cfg.embed_model if _cfg else os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small")
    _EMBED_DIMS = _cfg.embed_dims if (_cfg and getattr(_cfg, "embed_dims", None)) else int(os.getenv("OPENAI_EMBED_DIMS", "1536"))
    _emb = OpenAIEmbeddings(model=_EMBED_MODEL)

    def _embed(text: str) -> List[float]:
        try:
            return _emb.embed_query(text or "")
        except Exception:
            log.exception("[embed] OpenAI embed_query failed; returning zero vector")
            return [0.0] * _EMBED_DIMS
except Exception:
    _EMBED_DIMS = int(os.getenv("OPENAI_EMBED_DIMS", "1536"))

    def _embed(text: str) -> List[float]:
        return [0.0] * _EMBED_DIMS


# -------------------------------------------------------------------
# Elasticsearch helpers
# -------------------------------------------------------------------
def _es():
    """Return default ES client, configuring if necessary."""
    try:
        return connections.get_connection("default")
    except Exception:
        cfg = getattr(settings, "ELASTICSEARCH_DSL", None)
        if isinstance(cfg, dict) and "default" in cfg:
            connections.configure(**cfg)
            return connections.get_connection("default")
        raise RuntimeError("Elasticsearch 'default' connection is not configured.")

def _es_config() -> Dict[str, Any]:
    return {
        "index_chunks": getattr(settings, "ES_INDEX_KNOWLEDGE_CHUNKS", "knowledge_chunks"),
        "shards": int(getattr(settings, "ES_SHARDS", 1)),
        "replicas": int(getattr(settings, "ES_REPLICAS", 0)),
        "timeout": int(getattr(settings, "ES_REQUEST_TIMEOUT", 20)),
    }

def _chunk_mapping(dims: int, shards: int, replicas: int) -> Dict[str, Any]:
    """Define ES mapping for knowledge chunks"""
    return {
        "settings": {"number_of_shards": shards, "number_of_replicas": replicas},
        "mappings": {
            "properties": {
                "chunk_id": {"type": "keyword"},
                "knowledge_id": {"type": "integer"},
                "agent_id": {"type": "integer"},
                "title": {"type": "text"},
                "content": {"type": "text"},
                "meta": {"type": "object", "enabled": True},
                "created_at": {"type": "date"},
                "embedding": {
                    "type": "dense_vector",
                    "dims": dims,
                    "index": True,
                    "similarity": "cosine",
                },
            }
        },
    }

def _ensure_chunk_index(es, name: str, shards: int, replicas: int):
    """Create the chunk index if not existing."""
    try:
        if not es.indices.exists(index=name):
            es.indices.create(index=name, body=_chunk_mapping(_EMBED_DIMS, shards, replicas))
            log.info("[chunks] created index=%s", name)
    except Exception:
        log.exception("[chunks] ensure index failed name=%s", name)


# -------------------------------------------------------------------
# ES sync utilities (synchronous to avoid races)
# -------------------------------------------------------------------
def _sync_knowledge_meta_now(knowledge_id: int) -> None:
    """Synchronously update ES KnowledgeDocument (with refresh)."""
    try:
        doc = KnowledgeDocument()
        qs = Knowledge.objects.filter(pk=knowledge_id).only(
            "id", "agent_id", "title", "mime_type", "status", "meta", "created_at"
        )
        if qs.exists():
            doc.update(qs, refresh=True)  # force visibility now
    except Exception:
        log.exception("[meta] immediate knowledge sync failed id=%s", knowledge_id)

def _delete_knowledge_chunks(es, index_name: str, knowledge_id: int, *, timeout: int) -> None:
    """Delete all chunk docs for a Knowledge (used on delete or rebuild)."""
    try:
        es.delete_by_query(
            index=index_name,
            body={"query": {"term": {"knowledge_id": knowledge_id}}},
            conflicts="proceed",
            refresh=True,
            request_timeout=timeout,
        )
        log.info("[chunks] delete_by_query knowledge_id=%s index=%s", knowledge_id, index_name)
    except Exception:
        log.exception("[chunks] delete_by_query failed knowledge_id=%s", knowledge_id)


# -------------------------------------------------------------------
# Lightweight ES document sync tasks
# -------------------------------------------------------------------
@shared_task
def task_sync_knowledge_meta(knowledge_id: int, delete: bool = False) -> None:
    """Sync or remove a lightweight KnowledgeDocument."""
    try:
        doc = KnowledgeDocument()
        if delete:
            try:
                doc.get(id=knowledge_id).delete(ignore=404)
                log.info("[meta] deleted KnowledgeDocument id=%s", knowledge_id)
            except Exception:
                log.exception("[meta] delete KnowledgeDocument failed id=%s", knowledge_id)
            return

        qs = Knowledge.objects.filter(pk=knowledge_id).only(
            "id", "agent_id", "title", "mime_type", "status", "meta", "created_at"
        )
        if qs.exists():
            doc.update(qs, refresh=True)
            log.info("[meta] synced KnowledgeDocument id=%s", knowledge_id)
    except Exception:
        log.exception("[meta] knowledge sync failed id=%s", knowledge_id)

@shared_task
def task_sync_chat_meta(chat_id: int, delete: bool = False) -> None:
    """Sync or remove a ChatDocument (summary only)."""
    try:
        doc = ChatDocument()
        if delete:
            try:
                doc.get(id=chat_id).delete(ignore=404)
                log.info("[meta] deleted ChatDocument id=%s", chat_id)
            except Exception:
                log.exception("[meta] delete ChatDocument failed id=%s", chat_id)
            return

        qs = Chat.objects.filter(pk=chat_id).only(
            "id", "visitor_id", "query", "answer", "citations", "meta", "created_at"
        )
        if qs.exists():
            doc.update(qs, refresh=True)
            log.info("[meta] synced ChatDocument id=%s", chat_id)
    except Exception:
        log.exception("[meta] chat sync failed id=%s", chat_id)


# -------------------------------------------------------------------
# File handling: works for local or S3 (storage-agnostic)
# -------------------------------------------------------------------
@contextlib.contextmanager
def _local_path_for_filefield(ff: FieldFile) -> Generator[Path, None, None]:
    """
    Yield a local filesystem path for a FileField that may live on non-local
    storage (e.g., S3). If storage supports .path(), use it. Otherwise stream
    to a temp file and yield its Path.
    """
    # Try native .path() (FileSystemStorage)
    try:
        p = Path(ff.storage.path(ff.name))  # S3 raises NotImplementedError
        yield p
        return
    except (AttributeError, NotImplementedError):
        pass

    # Stream to a temporary local file for S3, etc.
    suffix = ""
    try:
        suffix = Path(ff.name).suffix
    except Exception:
        pass

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    try:
        with ff.open("rb"):  # ensures remote storages stream properly
            for chunk in ff.chunks():
                tmp.write(chunk)
        tmp.flush()
        tmp.close()
        yield Path(tmp.name)
    finally:
        try:
            os.unlink(tmp.name)
        except Exception:
            pass


# -------------------------------------------------------------------
# Chunk rebuild and embedding
# -------------------------------------------------------------------
@shared_task(bind=True, max_retries=2, acks_late=True)
def task_rebuild_chunks(self, knowledge_id: int) -> None:
    """Rebuild text chunks and embeddings for a Knowledge record."""
    k = Knowledge.objects.filter(pk=knowledge_id).select_related("agent").first()
    if not k or not k.file:
        log.warning("[chunks] knowledge=%s missing or no file; nothing to do", knowledge_id)
        return

    # Set processing in DB and ES synchronously (no race)
    Knowledge.objects.filter(pk=k.pk).update(status="processing")
    _sync_knowledge_meta_now(k.pk)
    log.info("[chunks] k=%s set status=processing", k.pk)

    # ES client + index readiness
    try:
        es = _es()
    except Exception:
        Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={"error": "es_unavailable"})
        _sync_knowledge_meta_now(k.pk)
        log.exception("[chunks] k=%s ES unavailable", k.pk)
        return

    cfg = _es_config()
    _ensure_chunk_index(es, cfg["index_chunks"], cfg["shards"], cfg["replicas"])

    # Work with a local path regardless of storage backend
    with _local_path_for_filefield(k.file) as path:
        if not path.exists():
            Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={"error": "file_missing"})
            _sync_knowledge_meta_now(k.pk)
            log.error("[chunks] k=%s local path missing", k.pk)
            return

        title = (k.title or path.name).strip() or path.name

        # Detect and extract text
        if not k.mime_type:
            try:
                mime = detect_mime(path)
                Knowledge.objects.filter(pk=k.pk).update(mime_type=mime)
                k.mime_type = mime
            except Exception:
                k.mime_type = "application/octet-stream"

        try:
            text = extract_text(path, k.mime_type)
        except Exception:
            log.exception("[chunks] k=%s extract_text failed", k.pk)
            text = ""

        file_size = path.stat().st_size if path.exists() else None
        if not text.strip():
            Knowledge.objects.filter(pk=k.pk).update(
                status="failed",
                meta={"error": "empty_content", "file_size_bytes": file_size, "mime_type": k.mime_type},
            )
            _sync_knowledge_meta_now(k.pk)
            log.error("[chunks] k=%s empty content; mime=%s size=%s", k.pk, k.mime_type, file_size)
            return

        # Save raw content to DB (not ES)
        Knowledge.objects.filter(pk=k.pk).update(content=text)

        # Compute metadata
        def _sha256(fpath: str) -> Optional[str]:
            try:
                h = hashlib.sha256()
                with open(fpath, "rb") as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(chunk)
                return h.hexdigest()
            except Exception:
                return None

        now = timezone.now().isoformat()
        prev_meta = k.meta or {}
        meta = {
            **prev_meta,
            "file_name": path.name,
            "file_size_bytes": file_size,
            "file_sha256": _sha256(str(path)),
            "mime_type": k.mime_type,
            "indexed_at": now,
        }

        # Chunking
        chunks = build_chunks(text, doc_title=title, max_len=300, overlap=120)
        if not chunks:
            Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={**meta, "error": "no_chunks"})
            _sync_knowledge_meta_now(k.pk)
            log.error("[chunks] k=%s produced no chunks", k.pk)
            return

        meta["chunk_count"] = len(chunks)
        log.info("[chunks] k=%s extracted=%s chars; chunks=%s; mime=%s",
                 k.pk, len(text), meta["chunk_count"], k.mime_type)

        try:
            _delete_knowledge_chunks(es, cfg["index_chunks"], k.pk, timeout=cfg["timeout"])
            es.indices.refresh(index=cfg["index_chunks"])
        except Exception:
            Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={**meta, "error": "delete_old_chunks_failed"})
            _sync_knowledge_meta_now(k.pk)
            log.exception("[chunks] k=%s failed to delete previous chunks", k.pk)
            return

        actions = [
            {
                "_op_type": "index",
                "_index": cfg["index_chunks"],
                "_id": f"{k.pk}:{i:06d}",
                "_source": {
                    "chunk_id": f"{k.pk}:{i:06d}",
                    "knowledge_id": k.pk,
                    "agent_id": k.agent_id,
                    "title": c.get("title") or title,
                    "content": c.get("content") or "",
                    "meta": meta,
                    "created_at": now,
                    "embedding": _embed(c.get("content") or ""),
                },
            }
            for i, c in enumerate(chunks)
        ]

        try:
            bulk(es, actions, request_timeout=cfg["timeout"])
            es.indices.refresh(index=cfg["index_chunks"])
        except Exception:
            Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={**meta, "error": "bulk_failed"})
            _sync_knowledge_meta_now(k.pk)
            log.exception("[chunks] k=%s bulk index failed", k.pk)
            return

        # Optional: sanity check the number of docs now in ES
        try:
            count = es.count(index=cfg["index_chunks"], body={"query": {"term": {"knowledge_id": k.pk}}})["count"]
            if count != meta["chunk_count"]:
                log.error("[chunks] k=%s mismatch: expected=%s, es_count=%s", k.pk, meta["chunk_count"], count)
        except Exception:
            log.exception("[chunks] k=%s post-bulk count check failed", k.pk)

    # Mark as indexed (DB) and sync to ES immediately
    Knowledge.objects.filter(pk=k.pk).update(status="indexed", meta=meta)
    _sync_knowledge_meta_now(k.pk)
    log.info("[chunks] k=%s set status=indexed", k.pk)


# -------------------------------------------------------------------
# Janitor: prune idle Visitors (default 30 minutes)
# -------------------------------------------------------------------
LOCK_KEY_PRUNE = "memory:prune_idle_visitors:lock"
COOLDOWN_KEY_PRUNE = "memory:prune_idle_visitors:recent"
LOCK_EXPIRE_S_PRUNE = 30
COOLDOWN_SECONDS_PRUNE = 30

def _acquire_lock(key: str, ttl: int) -> bool:
    try:
        return cache.add(key, True, timeout=ttl)  # atomic in most backends
    except Exception:
        log.exception("[memory] lock acquire error; proceeding without lock")
        return True

def _cooldown_ok(key: str, cooldown_s: int) -> bool:
    try:
        if cache.get(key):
            return False
        cache.set(key, True, timeout=cooldown_s)
        return True
    except Exception:
        return True

@shared_task(bind=True, max_retries=3, default_retry_delay=10, ignore_result=True)
def prune_idle_visitors(self, minutes: int = 30) -> None:
    """
    Delete visitors that have *no chats at all* and are older than `minutes`.
    If you want 'inactive regardless of having chats', switch to updated_at__lt=cutoff.
    """
    if not _cooldown_ok(COOLDOWN_KEY_PRUNE, COOLDOWN_SECONDS_PRUNE):
        log.info("[memory] prune_idle_visitors skipped: recent run")
        return
    if not _acquire_lock(LOCK_KEY_PRUNE, LOCK_EXPIRE_S_PRUNE):
        log.info("[memory] prune_idle_visitors skipped: already running")
        return

    try:
        cutoff = timezone.now() - timedelta(minutes=minutes)
        qs = (
            Visitor.objects
            .filter(created_at__lt=cutoff)
            .annotate(num_chats=Count("chats"))
            .filter(num_chats=0)
        )
        deleted, _ = qs.delete()
        log.info("[memory] prune_idle_visitors: minutes=%s, deleted=%s", minutes, deleted)
    except Exception as e:
        log.exception("[memory] prune_idle_visitors failed: %s", e)
    finally:
        cache.delete(LOCK_KEY_PRUNE)


# -------------------------------------------------------------------
# Document Indexing
# -------------------------------------------------------------------
# -------------------------------------------------------------------
# Helpers
# -------------------------------------------------------------------
def _mark_duplicate(obj: Document, *, winner_id: Optional[int], sha: Optional[str]) -> Dict[str, Any]:
    """
    Persist the document as a duplicate of winner_id.
    Clear sha256 to respect the partial unique constraint on (visitor, sha256).
    """
    meta = dict(obj.meta or {})
    meta["duplicate_of_id"] = winner_id
    if sha:
        meta["duplicate_sha256"] = sha

    obj.index_status = Document.IndexStatus.DUPLICATE
    obj.meta = _clean_json(meta)
    obj.sha256 = ""  # important: keep the partial-unique constraint satisfied

    with transaction.atomic():
        obj.save(
            update_fields=[
                "title",
                "content",
                "meta",
                "index_status",
                "normalized_name",
                "search_terms",
                "updated_at",
            ]
        )

    log.info(
        "[memory.index_document] duplicate id=%s -> existing_id=%s",
        obj.id,
        winner_id,
    )
    return {"status": str(Document.IndexStatus.DUPLICATE), "id": obj.id, "duplicate_of": winner_id}


# -------------------------------------------------------------------
# Document Indexing
# -------------------------------------------------------------------
@shared_task(bind=True, max_retries=2, default_retry_delay=5)
def index_document(self, document_id: int) -> dict:
    """
    Full extraction + indexing for a Document, with:
      - Early duplicate detection (same (visitor, sha256))
      - Race-safe fallback (IntegrityError -> mark DUPLICATE)
      - Clean handling of missing files / gone objects
    Returns a small dict suitable for logs/telemetry.
    """
    try:
        obj = Document.objects.get(id=document_id)
    except Document.DoesNotExist:
        log.info("[memory.index_document] document %s no longer exists", document_id)
        return {"status": "gone", "id": document_id}

    path = getattr(obj.file, "name", "")
    log.info("[memory.index_document] start id=%s path=%s", obj.id, path)

    # If file field is empty or storage missing, don't blow up Celery with retries
    if not path:
        log.warning("[memory.index_document] no file for id=%s", obj.id)
        with transaction.atomic():
            obj.index_status = Document.IndexStatus.FAILED
            meta = dict(obj.meta or {})
            meta["error"] = "no_file"
            obj.meta = _clean_json(meta)
            obj.save(update_fields=["index_status", "meta", "updated_at"])
        return {"status": "error", "id": obj.id, "error": "no_file"}

    try:
        # 1) Extract (fills title/content/meta and sets obj.sha256 on success)
        obj.extract_and_index()
        obj.refresh_search_terms()

        # Scrub text/JSON
        obj.title = _strip_ctrl(obj.title or "")
        obj.content = _strip_ctrl(obj.content or "")
        obj.meta = _clean_json(obj.meta or {})

        # If extraction failed, index_status will be FAILED and sha may be empty; persist and return.
        if obj.index_status == Document.IndexStatus.FAILED:
            with transaction.atomic():
                obj.save(
                    update_fields=[
                        "title",
                        "content",
                        "meta",
                        "index_status",
                        "normalized_name",
                        "search_terms",
                        "updated_at",
                    ]
                )
            log.info("[memory.index_document] completed id=%s status=%s", obj.id, obj.index_status)
            return {"status": str(obj.index_status), "id": obj.id, "visitor_id": obj.visitor_id}

        # 2) Early duplicate check (same visitor & sha, different id)
        if obj.sha256:
            dup = (
                Document.objects.filter(visitor_id=obj.visitor_id, sha256=obj.sha256)
                .exclude(id=obj.id)
                .only("id")
                .first()
            )
            if dup:
                return _mark_duplicate(obj, winner_id=dup.id, sha=obj.sha256)

        # 3) Save with sha256 (normal path). Race-safe against other workers.
        try:
            with transaction.atomic():
                obj.save(
                    update_fields=[
                        "title",
                        "content",
                        "meta",
                        "index_status",
                        "normalized_name",
                        "search_terms",
                        "sha256",
                        "updated_at",
                    ]
                )
        except IntegrityError:
            # Another worker won the race with the same (visitor, sha256)
            winner = (
                Document.objects.filter(visitor_id=obj.visitor_id, sha256=obj.sha256)
                .exclude(id=obj.id)
                .only("id")
                .first()
            )
            return _mark_duplicate(obj, winner_id=getattr(winner, "id", None), sha=obj.sha256)

        log.info("[memory.index_document] completed id=%s status=%s", obj.id, obj.index_status)
        return {"status": str(obj.index_status), "id": obj.id, "visitor_id": obj.visitor_id}

    except (OperationalError, DatabaseError) as e:
        # Transient DB issues: retry a couple of times
        log.exception("[memory.index_document] db error id=%s err=%s", obj.id, e)
        raise self.retry(exc=e)
    except Exception as e:
        # Non-transient extraction/storage issues: record and return error
        log.exception("[memory.index_document] failed id=%s err=%s", obj.id, e)
        return {"status": "error", "id": obj.id, "error": str(e)}