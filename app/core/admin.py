# core/admin.py
from __future__ import annotations

from typing import Optional

from django.contrib import admin, messages
from django.http import HttpRequest, HttpResponseRedirect
from django.urls import reverse

from .models import LLMConfig, RetrieveConfig


# ===== Base admin for cached single-active configs =====
class BaseActiveSingletonAdmin(admin.ModelAdmin):
    """
    Shared behaviors:
      - Prevent adding more than one row total (singleton UX)
      - If exactly one row exists, redirect list to its change view
      - Actions to activate/deactivate/bulk re-save/clear cache
    """

    # Common bits; subclasses can extend/override as needed
    list_filter = ("is_active", "updated_at")
    readonly_fields = ("created_at", "updated_at")
    actions = ("activate_selected", "deactivate_selected", "bulk_resave", "clear_cache")

    # ---- Singleton UX ----
    def has_add_permission(self, request: HttpRequest) -> bool:
        if self.model.objects.exists():
            return False
        return super().has_add_permission(request)

    def changelist_view(self, request: HttpRequest, extra_context=None):
        qs = self.model.objects.all()
        if qs.count() == 1:
            obj = qs.first()
            assert obj is not None
            url = reverse(
                f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change",
                args=[obj.pk],
            )
            return HttpResponseRedirect(url)
        return super().changelist_view(request, extra_context)

    # ---- Actions ----
    def activate_selected(self, request: HttpRequest, queryset):
        target = queryset.order_by("-updated_at").first()
        if target and not target.is_active:
            target.is_active = True
            # model.save() will auto-deactivate others + refresh cache (via mixin)
            target.save(update_fields=["is_active", "updated_at"])
            self.message_user(request, f"✅ Activated {getattr(target, 'name', target.pk)}", level=messages.SUCCESS)
        else:
            self.message_user(request, "ℹ️ No inactive config selected.", level=messages.INFO)

    def deactivate_selected(self, request: HttpRequest, queryset):
        count = 0
        for cfg in queryset:
            if cfg.is_active:
                cfg.is_active = False
                cfg.save(update_fields=["is_active", "updated_at"])
                count += 1
        self.message_user(request, f"📴 Deactivated {count} configuration(s).", level=messages.INFO)

    def bulk_resave(self, request: HttpRequest, queryset):
        # Triggers each model's _pre_save_compute + cache refresh
        for obj in queryset:
            obj.save()
        self.message_user(request, f"💾 Re-saved {queryset.count()} row(s).", level=messages.SUCCESS)

    def clear_cache(self, request: HttpRequest, queryset):
        """
        Clear the model-level cache key, then repopulate it from the active row (if any).
        Uses the mixin hooks on the model.
        """
        # Best effort: call classmethods if present
        deleted = False
        if hasattr(self.model, "_delete_cache"):
            self.model._delete_cache()  # type: ignore[attr-defined]
            deleted = True

        # Repopulate (if there is an active row)
        active = None  # type: Optional[object]
        if hasattr(self.model, "get_cached"):
            active = self.model.get_cached()  # type: ignore[attr-defined]

        msg = "🧹 Cache cleared"
        if active:
            msg += " and rebuilt from active row."
        elif deleted:
            msg += ". No active row to rebuild."
        self.message_user(request, msg, level=messages.SUCCESS)

    # Short descriptions for admin UI
    activate_selected.short_description = "✔️ Activate latest (one allowed)"
    deactivate_selected.short_description = "📴 Deactivate"
    bulk_resave.short_description = "💾 Bulk Save (recompute & re-cache)"
    clear_cache.short_description = "🧹 Clear cache (rebuild if active)"


# ===== LLMConfig =====
@admin.register(LLMConfig)
class LLMConfigAdmin(BaseActiveSingletonAdmin):
    list_display = (
        "name",
        "llm_service", "text_model", "embed_model",
        "stt_service", "stt_model",
        "token_limit", "context_limit", "history_limit", "embed_limit", "embed_dims",
        "is_active", "updated_at",
    )
    search_fields = (
        "name", "llm_service", "text_model", "embed_model", "stt_service", "stt_model",
    )
    list_filter = BaseActiveSingletonAdmin.list_filter + (
        "llm_service", "text_model", "embed_model",
        "stt_service", "stt_model",
    )
    readonly_fields = BaseActiveSingletonAdmin.readonly_fields + (
        "token_limit", "context_limit", "history_limit", "embed_limit", "embed_dims",
    )
    fieldsets = (
        ("Identity", {"fields": ("name", "llm_service", "is_active")}),
        ("Models", {"fields": ("text_model", "embed_model")}),
        ("STT", {"fields": ("stt_service", "stt_model")}),
        ("Computed Limits (read-only)", {
            "fields": ("token_limit", "context_limit", "history_limit", "embed_limit", "embed_dims"),
        }),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


# ===== RetrieveConfig =====
@admin.register(RetrieveConfig)
class RetrieveConfigAdmin(BaseActiveSingletonAdmin):
    list_display = (
        "name",
        "bm25_candidates", "knn_k", "knn_num_candidates",
        "hybrid_alpha", "rerank_top_k", "final_top_n",
        "rerank_model", "rerank_enabled", "request_timeout",
        "structure_use_llm", "structure_max_sections", "structure_windows",
        "is_active", "updated_at",
    )
    list_filter = BaseActiveSingletonAdmin.list_filter + ("rerank_enabled",)
    search_fields = ("name", "rerank_model")
    fieldsets = (
        ("Identity", {"fields": ("name", "is_active")}),
        ("Retrieval", {"fields": (
            "bm25_candidates", "knn_k", "knn_num_candidates",
            "hybrid_alpha", "rerank_top_k", "final_top_n",
            "rerank_model", "rerank_enabled", "request_timeout",
        )}),
        ("Structure", {"fields": ("structure_use_llm", "structure_max_sections", "structure_windows")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


# Change the main title of the admin site
admin.site.site_header = "Invatex Admin Panel"

# Change the text on the browser tab and the top-left corner
admin.site.site_title = "Invatex Admin Portal"

# Change the title on the login page
admin.site.index_title = "Welcome to Invatex Admin Dashboard"
