# memory/signals.py
from __future__ import annotations

import os
import logging
from typing import Iterable, Optional, Set, Callable

from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from elasticsearch_dsl.connections import connections

from .models import Knowledge, Chat
from .tasks import (
    task_sync_knowledge_meta,
    task_sync_chat_meta,
    task_rebuild_chunks,
    task_update_chunk_fields,
)

log = logging.getLogger(__name__)

# Only these field changes should trigger a chunk rebuild on update.
IMPACT_FIELDS: Set[str] = {
    "file", "mime_type", "content",
    # add other fields that change chunk TEXT/structure here
}

# -------------------------------------------------------------------
# Helpers
# -------------------------------------------------------------------
def _changed_fields(update_fields: Optional[Iterable[str]], created: bool) -> Set[str]:
    if created or not update_fields:
        return set()
    return {str(f) for f in update_fields}

def _on_commit(fn: Callable[[], None]) -> None:
    try:
        transaction.on_commit(fn)
    except Exception:
        try:
            fn()
        except Exception:
            log.exception("[signals] on_commit immediate fn failed")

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

def _es_config():
    """Safely resolve ES index + timeout strictly from Django settings."""
    return {
        "index_chunks": getattr(settings, "ES_INDEX_KNOWLEDGE_CHUNKS", "knowledge_chunks"),
        "timeout": int(getattr(settings, "ES_REQUEST_TIMEOUT", 20)),
    }

# -------------------------------------------------------------------
# Knowledge signals
# -------------------------------------------------------------------
@receiver(post_save, sender=Knowledge)
def on_knowledge_saved(sender, instance: Knowledge, created: bool, update_fields=None, **kwargs):
    # Always mirror meta/document in ES
    _on_commit(lambda: task_sync_knowledge_meta.delay(instance.pk))

    changed = _changed_fields(update_fields, created)

    needs_rebuild = (
        created
        or (not update_fields)  # full save
        or bool(IMPACT_FIELDS.intersection(changed))
    )
    if needs_rebuild:
        _on_commit(lambda: task_rebuild_chunks.delay(instance.pk))
    else:
        if update_fields and "meta" in changed:
            _on_commit(lambda: task_update_chunk_fields.delay(instance.pk, {"meta": instance.meta}))
        if update_fields and "title" in changed:
            _on_commit(lambda: task_update_chunk_fields.delay(instance.pk, {"title": instance.title}))

@receiver(post_delete, sender=Knowledge)
def on_knowledge_deleted(sender, instance: Knowledge, **kwargs):
    def go():
        task_sync_knowledge_meta.delay(instance.pk, delete=True)

        cfg = _es_config()
        es = _es()
        if not es or not cfg["index_chunks"]:
            return
        try:
            es.delete_by_query(
                index=cfg["index_chunks"],
                body={
                    "query": {
                        "bool": {
                            "filter": [
                                {"term": {"knowledge_id": instance.pk}},
                                {"term": {"tenant.user_id": instance.user_id}},
                                {"term": {"tenant.agent_id": (instance.agent_id or 0)}},
                            ]
                        }
                    }
                },
                refresh=True,
                conflicts="proceed",
                request_timeout=cfg["timeout"],
            )
        except Exception:
            log.exception(
                "[signals] chunk delete_by_query failed (knowledge_id=%s, user_id=%s, agent_id=%s)",
                instance.pk, instance.user_id, (instance.agent_id or 0),
            )

    _on_commit(go)

# -------------------------------------------------------------------
# Chat signals
# -------------------------------------------------------------------
@receiver(post_save, sender=Chat)
def on_chat_saved(sender, instance: Chat, created: bool, update_fields=None, **kwargs):
    _on_commit(lambda: task_sync_chat_meta.delay(instance.pk))

@receiver(post_delete, sender=Chat)
def on_chat_deleted(sender, instance: Chat, **kwargs):
    _on_commit(lambda: task_sync_chat_meta.delay(instance.pk, delete=True))
