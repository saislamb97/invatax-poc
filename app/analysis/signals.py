# analysis/signals.py
from __future__ import annotations
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from django.db import transaction
from .models import History
from .tasks import task_sync_history
from analysis.models import Session
from notify.producers import emit

@receiver(post_save, sender=History)
def on_history_saved(sender, instance: History, created: bool, **kwargs):
    transaction.on_commit(lambda: task_sync_history.delay(instance.pk))

@receiver(post_delete, sender=History)
def on_history_deleted(sender, instance: History, **kwargs):
    transaction.on_commit(lambda: task_sync_history.delay(instance.pk, delete=True))

@receiver(post_save, sender=Session)
def on_session_created(sender, instance, created, **kwargs):
    if created:
        emit(
            user_id=instance.user_id,
            event="analysis.session_created",
            title="New analysis session",
            body=instance.title or f"Session #{instance.pk}",
            channels=["dashboard"]
        )