from __future__ import annotations
import os, logging, hashlib
from datetime import timedelta
from pathlib import Path
from typing import Generator
from django.db.models.fields.files import FieldFile
import tempfile
import contextlib
from typing import List, Dict, Any, Optional

from celery import shared_task
from django.conf import settings
from django.utils import timezone
from django.core.cache import cache
from django.db.models import Count
from elasticsearch_dsl.connections import connections
from elasticsearch.helpers import bulk
from langchain_openai import OpenAIEmbeddings

from core.selectors import get_llm_config
from .models import Knowledge, Chat, Visitor
from .documents import KnowledgeDocument, ChatDocument
from .extract import extract_text, detect_mime
from .structure import build_chunks

log = logging.getLogger(__name__)

# -------------------------------------------------------------------
# Embedding setup (OpenAI)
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
    """Define ES mapping for knowledge chunks."""
    return {
        "settings": {"number_of_shards": shards, "number_of_replicas": replicas},
        "mappings": {
            "properties": {
                "chunk_id": {"type": "keyword"},
                "knowledge_id": {"type": "integer"},
                "agent_id": {"type": "integer"},
                "version": {"type": "integer"},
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
    except Exception:
        log.exception("[chunks] ensure index failed")


# -------------------------------------------------------------------
# Lightweight ES document sync
# -------------------------------------------------------------------
@shared_task
def task_sync_knowledge_meta(knowledge_id: int, delete: bool = False) -> None:
    """Sync or remove a lightweight KnowledgeDocument."""
    try:
        doc = KnowledgeDocument()
        if delete:
            try:
                doc.get(id=knowledge_id).delete(ignore=404)
            except Exception:
                pass
            return

        qs = Knowledge.objects.filter(pk=knowledge_id).only(
            "id", "agent_id", "title", "mime_type", "status", "meta", "created_at"
        )
        if qs.exists():
            doc.update(qs)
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
            except Exception:
                pass
            return

        qs = Chat.objects.filter(pk=chat_id).only(
            "id", "visitor_id", "query", "citations", "meta", "created_at"
        )
        if qs.exists():
            doc.update(qs)
    except Exception:
        log.exception("[meta] chat sync failed id=%s", chat_id)


@contextlib.contextmanager
def _local_path_for_filefield(ff: FieldFile) -> Generator[Path, None, None]:
    """
    Yield a local filesystem path for a FileField that may live on non-local
    storage (e.g., S3). If storage supports .path(), use it. Otherwise stream
    to a temp file and yield its Path.
    """
    # Try native .path() (FileSystemStorage)
    try:
        p = Path(ff.storage.path(ff.name))  # S3 will raise NotImplementedError
        yield p
        return
    except (AttributeError, NotImplementedError):
        pass

    # Stream to a temporary local file for S3, etc.
    tmp = tempfile.NamedTemporaryFile(delete=False)
    try:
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
        return

    Knowledge.objects.filter(pk=k.pk).update(status="processing")

    es, cfg = _es(), _es_config()
    if not es:
        Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={"error": "es_unavailable"})
        task_sync_knowledge_meta.delay(k.pk)
        return

    _ensure_chunk_index(es, cfg["index_chunks"], cfg["shards"], cfg["replicas"])

    # Work with a local path regardless of storage backend
    with _local_path_for_filefield(k.file) as path:
        if not path.exists():
            Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={"error": "file_missing"})
            task_sync_knowledge_meta.delay(k.pk)
            return

        title = k.title or path.name

        # Detect and extract text
        if not k.mime_type:
            try:
                k.mime_type = detect_mime(path)
                Knowledge.objects.filter(pk=k.pk).update(mime_type=k.mime_type)
            except Exception:
                k.mime_type = "application/octet-stream"

        try:
            text = extract_text(path, k.mime_type)
        except Exception:
            text = ""

        if not text.strip():
            Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={"error": "empty_content"})
            task_sync_knowledge_meta.delay(k.pk)
            return

        # Save content to DB (not to ES)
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

        file_size = path.stat().st_size if path.exists() else None
        now = timezone.now().isoformat()

        meta = {
            **(k.meta or {}),
            "version": int((k.meta or {}).get("version", 0)) + 1,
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
            task_sync_knowledge_meta.delay(k.pk)
            return

        version = meta["version"]
        actions = [
            {
                "_op_type": "index",
                "_index": cfg["index_chunks"],
                "_id": f"{k.pk}:v{version}:{i:06d}",
                "_source": {
                    "chunk_id": f"{k.pk}:v{version}:{i:06d}",
                    "knowledge_id": k.pk,
                    "agent_id": k.agent_id,
                    "version": version,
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
        except Exception:
            Knowledge.objects.filter(pk=k.pk).update(status="failed", meta={**meta, "error": "bulk_failed"})
            task_sync_knowledge_meta.delay(k.pk)
            return

    # Mark as indexed
    Knowledge.objects.filter(pk=k.pk).update(status="indexed", meta=meta)
    task_sync_knowledge_meta.delay(k.pk)

# -------------------------------------------------------------------
# Janitor: prune idle Visitors (default 30 minutes)
# -------------------------------------------------------------------
LOCK_KEY_PRUNE       = "memory:prune_idle_visitors:lock"
COOLDOWN_KEY_PRUNE   = "memory:prune_idle_visitors:recent"
LOCK_EXPIRE_S_PRUNE  = 30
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


def trigger_prune_idle_visitors(*, force: bool = False, minutes: int = 30) -> bool:
    if not force and not _cooldown_ok(COOLDOWN_KEY_PRUNE, COOLDOWN_SECONDS_PRUNE):
        log.info("[memory] trigger_prune_idle_visitors skipped: recent run")
        return False
    if not _acquire_lock(LOCK_KEY_PRUNE, LOCK_EXPIRE_S_PRUNE):
        log.info("[memory] trigger_prune_idle_visitors skipped: already running")
        return False
    try:
        prune_idle_visitors.delay(minutes=minutes)
        log.info("[memory] dispatched prune_idle_visitors(minutes=%s)", minutes)
        return True
    except Exception as e:
        log.exception("[memory] failed to enqueue prune_idle_visitors: %s", e)
        return False
    finally:
        cache.delete(LOCK_KEY_PRUNE)
