from __future__ import annotations
import os
import json
from django import forms
from django.contrib import admin, messages
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from .models import Knowledge, Chat, Visitor, Document
from memory.doc_extract import SUPPORTED_EXTS


# ==========================================================
# Utilities
# ==========================================================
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


# ==========================================================
# Knowledge
# ==========================================================
@admin.register(Knowledge)
class KnowledgeAdmin(PrettyMixin, admin.ModelAdmin):
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_select_related = ("user", "agent")
    list_per_page = 25

    list_display = (
        "title",
        "user",
        "agent",
        "mime_type",
        "status",
        "created_at",
    )
    list_filter = ("status", "mime_type", "user", "agent", "created_at")
    search_fields = ("title", "meta")

    readonly_fields = (
        "created_at",
        "updated_at",
        "file_info",
        "mime_type",
        "content_preview",
        "meta_pretty",
    )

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
        label = f"{obj.file.name}" + (
            f" ({size} bytes)" if isinstance(size, int) else ""
        )
        return format_html("<code>{}</code>", label)

    @admin.display(description="Content (preview)")
    def content_preview(self, obj: Knowledge):
        return self._preview(obj.content, 800)

    @admin.display(description="Meta")
    def meta_pretty(self, obj: Knowledge):
        return self._json_pretty(obj.meta)


# ==========================================================
# Visitor
# ==========================================================
@admin.register(Visitor)
class VisitorAdmin(admin.ModelAdmin):
    """Admin view for visitor tracking (includes optional API user linkage)."""

    date_hierarchy = "created_at"
    ordering = ("-updated_at",)
    list_select_related = ("user", "agent", "api_user")
    list_per_page = 25

    list_display = (
        "thread_id",
        "user",
        "agent",
        "api_user_display",
        "ip_address",
        "origin",
        "updated_at",
    )
    list_filter = ("agent", "user", "origin", "created_at", "api_user__api_auth")
    search_fields = ("thread_id", "ip_address", "origin", "api_user__external_user_id")

    readonly_fields = ("created_at", "updated_at")

    fieldsets = (
        (None, {"fields": ("user", "agent", "thread_id")}),
        ("Linked API User", {"fields": ("api_user",)}),
        ("Visitor Info", {"fields": ("ip_address", "origin")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="API User")
    def api_user_display(self, obj: Visitor):
        if obj.api_user:
            return format_html(
                "<b>{}</b> ({})",
                obj.api_user.external_user_id,
                obj.api_user.api_auth.name,
            )
        return mark_safe("<em>—</em>")


# ==========================================================
# Chat
# ==========================================================
@admin.register(Chat)
class ChatAdmin(PrettyMixin, admin.ModelAdmin):
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_select_related = ("visitor", "visitor__user", "visitor__agent")
    list_per_page = 25

    list_display = (
        "visitor_thread",
        "agent_display",
        "user_display",
        "query_preview",
        "created_at",
    )
    list_filter = ("visitor__user", "visitor__agent", "created_at")
    search_fields = (
        "query",
        "answer",
        "visitor__thread_id",
        "visitor__origin",
        "visitor__ip_address",
    )

    readonly_fields = (
        "created_at",
        "updated_at",
        "visitor",
        "agent_display",
        "user_display",
        "query_preview_full",
        "answer_preview_full",
        "citations_pretty",
        "meta_pretty",
    )

    fieldsets = (
        (None, {"fields": ("visitor", "agent_display", "user_display")}),
        ("Query / Answer", {"fields": ("query_preview_full", "answer_preview_full")}),
        ("Citations", {"fields": ("citations_pretty",)}),
        ("Meta", {"fields": ("meta_pretty",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    # ---- virtual columns / readonly fields ----
    @admin.display(description="Thread")
    def visitor_thread(self, obj: Chat):
        return getattr(obj.visitor, "thread_id", "—")

    @admin.display(description="Agent")
    def agent_display(self, obj: Chat):
        return getattr(obj.visitor, "agent", "—")

    @admin.display(description="User")
    def user_display(self, obj: Chat):
        return getattr(obj.visitor, "user", "—")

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


# ==========================================================
# Document
# ==========================================================

class DocumentAdminForm(forms.ModelForm):
    class Meta:
        model = Document
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        accept_attr = ",".join(sorted(SUPPORTED_EXTS))  # ".csv,.doc,.docx,..."
        if "file" in self.fields:
            self.fields["file"].widget.attrs.update({"accept": accept_attr})

    def clean_file(self):
        f = self.cleaned_data.get("file")
        if not f:
            return f
        ext = os.path.splitext(f.name)[1].lower()
        if ext not in SUPPORTED_EXTS:
            raise forms.ValidationError(
                f"Unsupported file type: {ext or 'unknown'}. "
                f"Allowed: {', '.join(sorted(SUPPORTED_EXTS))}"
            )
        return f


@admin.register(Document)
class DocumentAdmin(PrettyMixin, admin.ModelAdmin):
    form = DocumentAdminForm

    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_select_related = ("visitor", "visitor__user", "visitor__agent")
    list_per_page = 25

    list_display = (
        "display_name",
        "agent_display",
        "user_display",
        "visitor_thread",
        "size_kb",
        "index_status",
        "created_at",
    )
    list_filter = ("visitor__agent", "visitor__user", "index_status", "created_at")
    search_fields = ("title", "normalized_name", "sha256", "visitor__thread_id")

    readonly_fields = (
        "created_at",
        "updated_at",
        "file_link",
        "sha256",
        "normalized_name",
        "search_terms",
        "content_preview",
        "meta_pretty",
    )

    fields = (
        ("visitor",),
        ("title",),
        "file",
        ("index_status",),
        "content",
        ("created_at", "updated_at"),
        "file_link",
        ("sha256", "normalized_name"),
        "search_terms",
        "meta_pretty",
    )

    actions = ("action_extract_and_index", "mark_unindexed")

    # --- helpers / displays ---
    @admin.display(description="Thread")
    def visitor_thread(self, obj: Document):
        return getattr(obj.visitor, "thread_id", "—")

    @admin.display(description="Agent")
    def agent_display(self, obj: Document):
        return getattr(obj.visitor, "agent", "—")

    @admin.display(description="User")
    def user_display(self, obj: Document):
        return getattr(obj.visitor, "user", "—")

    @admin.display(description="Size (KB)")
    def size_kb(self, obj: Document):
        try:
            return f"{(obj.file.size // 1024):,}"
        except Exception:
            return "—"

    @admin.display(description="File")
    def file_link(self, obj: Document):
        if not obj.file:
            return mark_safe("<em>—</em>")
        try:
            url = obj.file.url
        except Exception:
            return mark_safe("<em>(no url)</em>")
        return mark_safe(f"<a href='{url}' target='_blank' rel='noopener'>download</a>")

    @admin.display(description="Content (preview)")
    def content_preview(self, obj: Document):
        return self._preview(obj.content, 800)

    @admin.display(description="Meta")
    def meta_pretty(self, obj: Document):
        return self._json_pretty(obj.meta, max_height=240)

    # --- actions ---
    @admin.action(description="Extract & index selected")
    def action_extract_and_index(self, request, queryset):
        ok = 0
        for doc in queryset:
            try:
                doc.extract_and_index()
                doc.refresh_search_terms()
                doc.save(
                    update_fields=[
                        "title",
                        "content",
                        "meta",
                        "index_status",
                        "normalized_name",
                        "search_terms",
                        "sha256",
                        "updated_at",
                    ]
                )
                ok += 1
            except Exception as e:
                self.message_user(request, f"Failed to reindex {doc.id}: {e}", level=messages.ERROR)
        self.message_user(request, f"Processed {ok} item(s).")

    @admin.action(description="Mark as unindexed")
    def mark_unindexed(self, request, queryset):
        from .models import Document as DocModel
        n = queryset.update(index_status=DocModel.IndexStatus.UNINDEXED)
        self.message_user(request, f"Marked {n} item(s) as unindexed.")
