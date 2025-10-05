# memory/admin.py
from __future__ import annotations

import json
from django.contrib import admin, messages
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from .models import Knowledge, Chat

# ---------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------
def _enqueue(task, *args) -> bool:
    """Try async; fall back to sync in dev. Return True on success."""
    try:
        task.delay(*args)
        return True
    except Exception:
        try:
            task(*args)  # type: ignore
            return True
        except Exception:
            return False


class PrettyMixin:
    """Tiny mixin for HTML previews & JSON pretty-print."""
    @staticmethod
    def _preview(text: str | None, limit: int = 300):
        if not text:
            return mark_safe("<em>—</em>")
        t = (text or "").strip()
        if len(t) > limit:
            t = t[:limit].rstrip() + "…"
        return format_html("{}", t)

    @staticmethod
    def _json_pretty(data, max_height: int = 320):
        if not data:
            return mark_safe("<em>—</em>")
        try:
            body = json.dumps(data, ensure_ascii=False, indent=2)
        except Exception:
            body = str(data)
        return mark_safe(
            f"<pre style='white-space:pre-wrap;max-height:{max_height}px;overflow:auto;margin:0'>{body}</pre>"
        )


# ---------------------------------------------------------------------
# Knowledge
# ---------------------------------------------------------------------
@admin.register(Knowledge)
class KnowledgeAdmin(PrettyMixin, admin.ModelAdmin):
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_select_related = ("user", "agent")
    list_per_page = 25

    list_display = ("title", "user", "agent", "mime_type", "status", "chunks_count", "created_at")
    list_filter = ("status", "mime_type", "user", "agent", "created_at")
    search_fields = ("title", "meta")

    readonly_fields = ("created_at", "updated_at", "file_info", "mime_type", "content_preview", "meta_pretty")

    fieldsets = (
        (None, {"fields": ("user", "agent", "title", "status")}),
        ("File", {"fields": ("file", "file_info", "mime_type")}),
        ("Content", {"fields": ("content_preview",)}),
        ("Meta", {"fields": ("meta_pretty",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="File")
    def file_info(self, obj: Knowledge):
        if not obj.file:
            return mark_safe("<em>No file</em>")
        size = getattr(obj.file, "size", None)
        label = f"{obj.file.name}" + (f" ({size} bytes)" if isinstance(size, int) else "")
        return format_html("<code>{}</code>", label)

    @admin.display(description="Content (preview)")
    def content_preview(self, obj: Knowledge):
        return self._preview(obj.content, 800)

    @admin.display(description="Meta")
    def meta_pretty(self, obj: Knowledge):
        return self._json_pretty(obj.meta)

    @admin.display(description="Chunks")
    def chunks_count(self, obj: Knowledge):
        try:
            return int((obj.meta or {}).get("chunks", 0))
        except Exception:
            return "—"


# ---------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------
@admin.register(Chat)
class ChatAdmin(PrettyMixin, admin.ModelAdmin):
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_select_related = ("user", "agent")
    list_per_page = 25

    list_display = ("user", "agent", "visitor_id", "query_preview", "created_at")
    list_filter = ("user", "agent", "created_at")
    search_fields = ("visitor_id", "query", "answer")
    readonly_fields = ("created_at", "updated_at", "query_preview_full", "answer_preview_full", "citations_pretty", "meta_pretty")

    fieldsets = (
        (None, {"fields": ("user", "agent", "visitor_id")}),
        ("Query / Answer", {"fields": ("query_preview_full", "answer_preview_full")}),
        ("Citations", {"fields": ("citations_pretty",)}),
        ("Meta", {"fields": ("meta_pretty",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="Query")
    def query_preview(self, obj: Chat):
        return self._preview(obj.query, 120)

    @admin.display(description="Query (full)")
    def query_preview_full(self, obj: Chat):
        return self._preview(obj.query, 1200)

    @admin.display(description="Answer (full)")
    def answer_preview_full(self, obj: Chat):
        return self._preview(obj.answer, 2000)

    @admin.display(description="Citations")
    def citations_pretty(self, obj: Chat):
        return self._json_pretty(obj.citations, max_height=240)

    @admin.display(description="Meta")
    def meta_pretty(self, obj: Chat):
        return self._json_pretty(obj.meta, max_height=240)
