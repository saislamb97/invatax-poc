# notify/admin.py
from __future__ import annotations

import json
from django.contrib import admin
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from .models import Notification, NotificationPreference


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "key",
        "short_title",
        "level",
        "seen",
        "created_at",
        "channel_badges",
    )
    list_filter = ("level", "seen", "channels", "created_at")
    search_fields = ("title", "body", "key", "user__email")
    autocomplete_fields = ("user",)
    date_hierarchy = "created_at"
    ordering = ("-created_at",)

    fieldsets = (
        (None, {"fields": ("user", "key", "title", "body", "level", "channels", "seen")}),
        ("Extra", {"fields": ("data", "created_at")}),
    )
    readonly_fields = ("created_at",)

    def short_title(self, obj: Notification) -> str:
        return obj.title if len(obj.title) < 40 else obj.title[:37] + "..."
    short_title.short_description = "Title"

    def channel_badges(self, obj: Notification) -> str:
        if not obj.channels:
            return "-"
        return mark_safe(" ".join([f"<span style='padding:2px 6px; border-radius:4px; background:#eee'>{c}</span>" for c in obj.channels]))
    channel_badges.short_description = "Channels"

    def pretty_data(self, obj: Notification) -> str:
        try:
            return format_html("<pre style='white-space:pre-wrap'>{}</pre>", json.dumps(obj.data, indent=2))
        except Exception:
            return str(obj.data)
    pretty_data.short_description = "Data"


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "key", "email_enabled", "dashboard_enabled")
    list_filter = ("email_enabled", "dashboard_enabled")
    search_fields = ("user__email", "key")
    autocomplete_fields = ("user",)
    ordering = ("user", "key")
