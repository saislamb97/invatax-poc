from __future__ import annotations
import uuid
from django.db import models
from django.utils import timezone

from memory.utils import knowledge_upload_path
from user.models import User, ApiClient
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
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="%(class)ss")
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
    file = models.FileField(upload_to=knowledge_upload_path, null=True, blank=True)
    mime_type = models.CharField(max_length=100, blank=True, default="")
    title = models.CharField(max_length=300, blank=True, default="")
    meta = models.JSONField(default=dict, blank=True)
    content = models.TextField(blank=True, default="")

    status = models.CharField(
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
        indexes = [
            models.Index(fields=["user", "agent", "created_at"]),
            models.Index(fields=["status", "created_at"]),
        ]
        verbose_name = "Knowledge"
        verbose_name_plural = "Knowledge"

    def __str__(self) -> str:
        return self.title or (self.file.name if self.file else f"Knowledge#{self.pk}")


# ---------------------------------------------------------------------
# ApiUser: third-party external users
# ---------------------------------------------------------------------
class ApiUser(TimeStampedModel):
    """
    Represents an external end-user coming via an API client (third-party).
    Each visitor/session can optionally be tied to an ApiUser for mapping.
    """

    api_client = models.ForeignKey(
        ApiClient, on_delete=models.CASCADE, related_name="api_users", db_index=True
    )
    external_user_id = models.CharField(
        max_length=255,
        help_text="The unique user ID provided by the third-party system.",
        db_index=True,
    )

    class Meta:
        unique_together = ("api_client", "external_user_id")
        indexes = [models.Index(fields=["api_client", "external_user_id"])]
        verbose_name = "API User"
        verbose_name_plural = "API Users"
        ordering = ["-created_at"]

    def __str__(self):
        return f"ApiUser<{self.api_client.name}:{self.external_user_id}>"


# ---------------------------------------------------------------------
# Visitor
# ---------------------------------------------------------------------
def generate_thread_id() -> str:
    """Generate a prefixed 16-character thread ID like 'user_a12f9b3e87d41c9f'."""
    return f"user_{uuid.uuid4().hex[:16]}"


class Visitor(TenantModel, TimeStampedModel):
    """Represents a visitor interacting with an Agent."""

    thread_id = models.CharField(
        max_length=100, unique=True, db_index=True, default=generate_thread_id
    )
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    origin = models.CharField(max_length=500, blank=True, default="")

    # 🔗 Optional link to an API user (if visitor originated from external API)
    api_user = models.ForeignKey(
        ApiUser, on_delete=models.SET_NULL, related_name="visitors", null=True, blank=True
    )

    class Meta:
        indexes = [models.Index(fields=["user", "agent", "created_at"])]
        ordering = ["-created_at"]
        verbose_name = "Visitor"
        verbose_name_plural = "Visitors"

    def __str__(self) -> str:
        return f"Visitor<{self.thread_id}>"


# ---------------------------------------------------------------------
# Chat history
# ---------------------------------------------------------------------
class Chat(TimeStampedModel):
    """Chat history between a visitor and an agent."""

    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="chats", db_index=True
    )
    query = models.TextField()
    answer = models.TextField(blank=True, default="")
    citations = models.JSONField(default=list, blank=True)
    meta = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["visitor", "created_at"]),
            models.Index(fields=["created_at"]),
        ]
        verbose_name = "Chat"
        verbose_name_plural = "Chats"

    def __str__(self):
        return (
            f"Chat:visitor={self.visitor.thread_id}, "
            f"agent={self.visitor.agent.bot_id} @ {self.created_at:%Y-%m-%d %H:%M}"
        )
