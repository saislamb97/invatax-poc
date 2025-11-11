from __future__ import annotations
import logging
from typing import Iterable, Optional, Set, Callable

from django.db import transaction
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from .models import Document
from .models import Knowledge, Chat, Visitor
from .tasks import (
    task_sync_knowledge_meta,
    task_sync_chat_meta,
    task_rebuild_chunks,
    _es, _es_config, 
    _delete_knowledge_chunks,
    index_document
)

log = logging.getLogger(__name__)

# -------------------------------------------------------------------
# Config
# -------------------------------------------------------------------
IMPACT_FIELDS: Set[str] = {"file", "mime_type"}

def _changed(update_fields: Optional[Iterable[str]], created: bool) -> Set[str]:
    """Return the set of changed fields (empty on create)."""
    return set(update_fields or []) if not created else set()

def _on_commit(fn: Callable[[], None]) -> None:
    """Safely run task after DB commit, fallback immediate if no transaction."""
    try:
        transaction.on_commit(fn)
    except Exception:
        try:
            fn()
        except Exception:
            log.exception("[signals] on_commit immediate execution failed")

# -------------------------------------------------------------------
# Knowledge signals
# -------------------------------------------------------------------
@receiver(post_save, sender=Knowledge)
def on_knowledge_saved(sender, instance: Knowledge, created: bool, update_fields=None, **kwargs):
    """
    Rebuild chunks if created or if impactful fields changed.
    Otherwise (e.g., title/meta changes only), sync the lightweight ES doc.
    """
    changed = _changed(update_fields, created)

    def enqueue_rebuild():
        task_rebuild_chunks.delay(instance.pk)

    def enqueue_meta_sync():
        task_sync_knowledge_meta.delay(instance.pk)

    if created or not update_fields or (IMPACT_FIELDS & changed):
        _on_commit(enqueue_rebuild)
    else:
        _on_commit(enqueue_meta_sync)

@receiver(post_delete, sender=Knowledge)
def on_knowledge_deleted(sender, instance: Knowledge, **kwargs):
    """
    Delete KnowledgeDocument and its chunk docs in ES.
    """
    def do_cleanup():
        # delete the lightweight KnowledgeDocument
        task_sync_knowledge_meta.delay(instance.pk, delete=True)
        # delete the per-chunk docs
        try:
            es = _es()
            cfg = _es_config()
            _delete_knowledge_chunks(es, cfg["index_chunks"], instance.pk, timeout=cfg["timeout"])
        except Exception:
            log.exception("[signals] failed to delete chunks for knowledge_id=%s", instance.pk)

    _on_commit(do_cleanup)

# -------------------------------------------------------------------
# Chat signals
# -------------------------------------------------------------------
@receiver(post_save, sender=Chat)
def on_chat_saved(sender, instance: Chat, created: bool, **kwargs):
    """Sync ChatDocument and update visitor's last activity."""
    _on_commit(lambda: task_sync_chat_meta.delay(instance.pk))
    if created:
        Visitor.objects.filter(pk=instance.visitor_id).update(updated_at=instance.created_at)

@receiver(post_delete, sender=Chat)
def on_chat_deleted(sender, instance: Chat, **kwargs):
    """Remove ChatDocument from ES on delete."""
    _on_commit(lambda: task_sync_chat_meta.delay(instance.pk, delete=True))

@receiver(post_save, sender=Document)
def enqueue_index_on_save(sender, instance: Document, created: bool, **kwargs):
    """
    Enqueue document indexing whenever a Document is saved.

    - Runs for both create and update.
    - Skips if the document is already indexed or has no file.
    - Defers the Celery task until after DB commit (safe for admin/uploads).
    """

    try:
        # Skip if no file exists or Celery shouldn’t re-index
        if not instance.file:
            log.warning("document.enqueue: skipped (no file) id=%s", instance.id)
            return

        should_enqueue = created or instance.index_status == Document.IndexStatus.UNINDEXED
        if not should_enqueue:
            log.debug("document.enqueue: skipped id=%s (index_status=%s)", instance.id, instance.index_status)
            return

        def _enqueue():
            log.info(
                "document.enqueue: triggering index_document for id=%s visitor=%s path=%s",
                instance.id,
                instance.visitor_id,
                getattr(instance.file, "name", ""),
            )
            try:
                index_document.delay(instance.id)
            except Exception as e:
                log.exception("document.enqueue: Celery dispatch failed for id=%s: %s", instance.id, e)

        # Run only after transaction commit (safe for admin + file upload)
        transaction.on_commit(_enqueue)

    except Exception:
        log.exception(
            "document.enqueue: failed for id=%s visitor=%s",
            getattr(instance, "id", None),
            getattr(instance, "visitor_id", None),
        )
