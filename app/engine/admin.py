# engine/admin.py
from __future__ import annotations

from django.contrib import admin, messages
from engine.models import RetrieveConfig
from django.urls import reverse
from django.http import HttpResponseRedirect

# ---------- RetrieveConfig ----------
@admin.register(RetrieveConfig)
class RetrieveConfigAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "bm25_candidates", "knn_k", "knn_num_candidates",
        "hybrid_alpha", "rerank_top_k", "final_top_n",
        "rerank_model", "rerank_enabled", "request_timeout",
        "structure_use_llm", "structure_max_sections", "structure_windows",
        "is_active", "updated_at",
    )
    list_filter = ("is_active", "rerank_enabled", "updated_at")
    search_fields = ("name", "rerank_model", "rerank_enabled", "structure_use_llm")
    readonly_fields = ("created_at", "updated_at")
    actions = ["activate_selected", "deactivate_selected", "bulk_resave", "clear_retrieve_cache"]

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

    # Singleton UX
    def has_add_permission(self, request):
        if RetrieveConfig.objects.exists():
            return False
        return super().has_add_permission(request)

    def changelist_view(self, request, extra_context=None):
        qs = RetrieveConfig.objects.all()
        if qs.count() == 1:
            obj = qs.first()
            url = reverse(
                f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change",
                args=[obj.pk],
            )
            return HttpResponseRedirect(url)
        return super().changelist_view(request, extra_context)

    def activate_selected(self, request, queryset):
        target = queryset.order_by("-updated_at").first()
        if target and not target.is_active:
            target.is_active = True
            target.save(update_fields=["is_active", "updated_at"])
            self.message_user(request, f"✅ Activated {target.name}", level=messages.SUCCESS)
        else:
            self.message_user(request, "ℹ️ No inactive config selected.", level=messages.INFO)

    def deactivate_selected(self, request, queryset):
        count = 0
        for cfg in queryset:
            if cfg.is_active:
                cfg.is_active = False
                cfg.save(update_fields=["is_active", "updated_at"])
                count += 1
        self.message_user(request, f"📴 Deactivated {count} configuration(s).", level=messages.INFO)

    def bulk_resave(self, request, queryset):
        for obj in queryset:
            obj.save()
        self.message_user(request, f"💾 Re-saved {queryset.count()} row(s).", level=messages.SUCCESS)

    activate_selected.short_description = "✔️ Activate latest (one allowed)"
    deactivate_selected.short_description = "📴 Deactivate"
    bulk_resave.short_description = "💾 Bulk Save (re-cache)"
