# analysis/models.py
from django.db import models
from user.models import User
from django.utils import timezone
from agent.models import Agent
from django.contrib.postgres.indexes import GinIndex


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True

class Session(TimeStampedModel):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="analysis_sessions")
    agents = models.ManyToManyField(
        Agent,
        related_name="analysis_sessions",
        blank=True,
        help_text="Agents involved in this session.",
    )
    title = models.CharField(max_length=255, blank=True)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "created_at"]),  # ✅ valid
            models.Index(fields=["created_at"]),
        ]

    def __str__(self):
        return self.title or f"Session {self.pk}"


class History(TimeStampedModel):
    """
    A single interaction (question/answer) inside a session.
    """
    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name="analysis_histories")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="analysis_histories")

    question = models.TextField()
    answer = models.TextField(blank=True, null=True)
    citations = models.JSONField(default=list, blank=True)
    meta = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["session", "created_at"]),
            models.Index(fields=["created_at"]),
            GinIndex(fields=["meta"]),  # PostgreSQL only
        ]

    def __str__(self):
        return f"History in Session {self.session_id}: {self.question[:50]}..."
