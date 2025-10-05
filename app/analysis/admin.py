# analysis/admin.py
from __future__ import annotations

import json
from django.contrib import admin
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from .models import Session, History


# ---------------------------------------------------------------------
# Shared helpers (mirror engine PrettyMixin)
# ---------------------------------------------------------------------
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
# Session
# ---------------------------------------------------------------------
@admin.register(Session)
class SessionAdmin(PrettyMixin, admin.ModelAdmin):
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_select_related = ("user",)  # M2M can't be select_related
    list_per_page = 25
    filter_horizontal = ("agents",)

    list_display = ("id", "title_or_id", "user", "agents_summary", "created_at")
    list_filter = ("user", "agents", "created_at")
    search_fields = ("id", "title", "description", "user__email", "agents__name")

    readonly_fields = ("created_at", "updated_at", "description_preview")

    fieldsets = (
        (None, {"fields": ("user", "agents", "title")}),
        ("Description", {"fields": ("description_preview",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="Title")
    def title_or_id(self, obj: Session):
        return obj.title or f"Session {obj.pk}"

    @admin.display(description="Agents")
    def agents_summary(self, obj: Session):
        names = list(obj.agents.values_list("name", flat=True))
        if not names:
            return mark_safe("<em>—</em>")
        head = ", ".join(names[:2])
        more = len(names) - 2
        return f"{head}" + (f" +{more}" if more > 0 else "")

    @admin.display(description="Description (preview)")
    def description_preview(self, obj: Session):
        return self._preview(obj.description, 800)


# ---------------------------------------------------------------------
# History
# ---------------------------------------------------------------------
@admin.register(History)
class HistoryAdmin(PrettyMixin, admin.ModelAdmin):
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_select_related = ("user", "session")
    list_per_page = 25

    list_display = ("user", "session", "question_preview", "created_at")
    list_filter = ("user", "session", "created_at")
    search_fields = ("question", "answer", "user__email", "session__title")

    readonly_fields = (
        "created_at",
        "updated_at",
        "question_preview_full",
        "answer_preview_full",
        "citations_pretty",
        "meta_pretty",
    )

    fieldsets = (
        (None, {"fields": ("session", "user")}),
        ("Question / Answer", {"fields": ("question_preview_full", "answer_preview_full")}),
        ("Citations", {"fields": ("citations_pretty",)}),
        ("Meta", {"fields": ("meta_pretty",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    # Use raw_id for speed on large datasets (optional but helpful)
    raw_id_fields = ("session", "user")

    @admin.display(description="Question")
    def question_preview(self, obj: History):
        return self._preview(obj.question, 120)

    @admin.display(description="Question (full)")
    def question_preview_full(self, obj: History):
        return self._preview(obj.question, 1200)

    @admin.display(description="Answer (full)")
    def answer_preview_full(self, obj: History):
        return self._preview(obj.answer, 2000)
    
    @admin.display(description="Citations")
    def citations_pretty(self, obj: History):
        return self._json_pretty(obj.citations, max_height=240)

    @admin.display(description="Meta")
    def meta_pretty(self, obj: History):
        return self._json_pretty(obj.meta, max_height=240)
