# notify/models.py
from __future__ import annotations
from django.conf import settings
from django.db import models
from django.utils import timezone

class Notification(models.Model):
    """
    A persisted dashboard notification.
    """
    LEVELS = (("info","Info"),("success","Success"),("warning","Warning"),("error","Error"))
    CHANNELS = (("dashboard","Dashboard"),("email","Email"))

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    key = models.CharField(max_length=100, db_index=True)            # e.g. user.logged_in
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")
    data = models.JSONField(default=dict, blank=True)                # {deep_link, ids...}
    level = models.CharField(max_length=10, choices=LEVELS, default="info")
    channels = models.JSONField(default=list, blank=True)            # ["dashboard", "email"]
    seen = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["user","seen","created_at"]),
            models.Index(fields=["key"]),
        ]

class NotificationPreference(models.Model):
    """
    Per-user event prefs (decide which keys are emailed vs dashboard-only).
    """
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notify_prefs")
    key = models.CharField(max_length=100)  # event key or namespace like "memory.*"
    email_enabled = models.BooleanField(default=False)
    dashboard_enabled = models.BooleanField(default=True)

    class Meta:
        unique_together = [("user","key")]
        indexes = [models.Index(fields=["user","key"])]
