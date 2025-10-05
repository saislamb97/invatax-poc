from __future__ import annotations
from django.db import models
from django.utils import timezone
from django.contrib.postgres.indexes import GinIndex

from memory.utils import knowledge_upload_path
from user.models import User
from agent.models import Agent


# ---------------------------------------------------------------------
# Base models
# ---------------------------------------------------------------------
class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class TenantModel(models.Model):
    user  = models.ForeignKey(User,  on_delete=models.CASCADE, related_name="%(class)ss")
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="%(class)ss")

    class Meta:
        abstract = True

    @property
    def tenant(self) -> tuple[int, int | None]:
        return (self.user_id, self.agent_id)


# ---------------------------------------------------------------------
# Knowledge: uploaded file + extracted text
# ---------------------------------------------------------------------
class Knowledge(TenantModel, TimeStampedModel):
    file        = models.FileField(upload_to=knowledge_upload_path, null=True, blank=True)
    mime_type   = models.CharField(max_length=100, blank=True, default="")
    title       = models.CharField(max_length=300, blank=True, default="")
    meta        = models.JSONField(default=dict, blank=True)

    content     = models.TextField(blank=True, default="")

    status      = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Pending"),
            ("processing", "Processing"),
            ("indexed", "Indexed"),
            ("failed", "Failed"),
        ],
        default="pending",
        db_index=True,
    )

    class Meta:
        ordering = ["-created_at"]
        indexes  = [
            models.Index(fields=["user", "agent", "created_at"]),
            models.Index(fields=["status", "created_at"]),
            GinIndex(fields=["meta"]),
        ]

    def __str__(self) -> str:
        return self.title or (self.file.name if self.file else f"Knowledge#{self.pk}")


# ---------------------------------------------------------------------
# Chat history
# ---------------------------------------------------------------------
class Chat(TenantModel, TimeStampedModel):
    """
    Chat history.
    - citations: stored in DB (list of dicts) and mirrored into ES for analytics/search.
    """
    visitor_id   = models.CharField(max_length=255, blank=True, db_index=True)
    query     = models.TextField()
    answer    = models.TextField(blank=True, default="")
    citations = models.JSONField(default=list, blank=True)  # [{chunk_id,title,file_name,score}]
    meta      = models.JSONField(default=dict, blank=True)  # {model, latency, ui, ...}

    class Meta:
        ordering = ["-created_at"]
        indexes  = [
            models.Index(fields=["user", "agent", "created_at"]),
            models.Index(fields=["visitor_id", "created_at"]),
            GinIndex(fields=["meta"]),
        ]

    def __str__(self) -> str:
        return f"Chat<{self.id}> u={self.user_id} a={self.agent_id} @ {self.created_at:%Y-%m-%d %H:%M}"
