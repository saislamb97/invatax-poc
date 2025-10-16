from __future__ import annotations
import logging
from typing import Iterable, Optional, Set, Callable

from django.db import transaction
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver

from .models import Knowledge, Chat, Visitor
from .tasks import (
    task_sync_knowledge_meta,
    task_sync_chat_meta,
    task_rebuild_chunks,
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
    """Sync Knowledge to ES and rebuild chunks if file/mime changed."""
    _on_commit(lambda: task_sync_knowledge_meta.delay(instance.pk))
    changed = _changed(update_fields, created)
    if created or not update_fields or IMPACT_FIELDS.intersection(changed):
        _on_commit(lambda: task_rebuild_chunks.delay(instance.pk))


@receiver(post_delete, sender=Knowledge)
def on_knowledge_deleted(sender, instance: Knowledge, **kwargs):
    """Delete KnowledgeDocument and its chunks from ES."""
    _on_commit(lambda: task_sync_knowledge_meta.delay(instance.pk, delete=True))


# -------------------------------------------------------------------
# Chat signals
# -------------------------------------------------------------------
@receiver(post_save, sender=Chat)
def on_chat_saved(sender, instance: Chat, created: bool, **kwargs):
    """Sync ChatDocument and update visitor's last activity."""
    _on_commit(lambda: task_sync_chat_meta.delay(instance.pk))

    # When a new chat is created, update the visitor's last activity timestamp
    if created:
        Visitor.objects.filter(pk=instance.visitor_id).update(updated_at=instance.created_at)


@receiver(post_delete, sender=Chat)
def on_chat_deleted(sender, instance: Chat, **kwargs):
    """Remove ChatDocument from ES on delete."""
    _on_commit(lambda: task_sync_chat_meta.delay(instance.pk, delete=True))
