# core/admin.py
from __future__ import annotations

from django.contrib import admin, messages
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.html import mark_safe
from django.utils.safestring import SafeString
from .models import ProjectConfig, LLMConfig, ProjectVideo


# =========== LLM CONFIG ===========
@admin.register(LLMConfig)
class LLMConfigAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "llm_service", "text_model", "embed_model",
        "tts_service", "tts_model",
        "stt_service", "stt_model",
        "token_limit", "context_limit", "history_limit", "embed_limit", "embed_dims",
        "is_active", "updated_at",
    )
    search_fields = (
        "name",
        "llm_service", "text_model", "embed_model",
        "tts_service", "tts_model",
        "stt_service", "stt_model",
    )
    list_filter = (
        "is_active",
        "llm_service", "text_model", "embed_model",
        "tts_service", "tts_model",
        "stt_service", "stt_model",
        "updated_at",
    )
    readonly_fields = (
        "created_at", "updated_at",
        "token_limit", "context_limit", "history_limit", "embed_limit", "embed_dims",
    )
    actions = ["activate_selected", "deactivate_selected", "bulk_resave", "clear_llm_cache"]

    fieldsets = (
        ("Identity", {"fields": ("name", "llm_service", "is_active")}),
        ("Models", {"fields": ("text_model", "embed_model")}),
        ("TTS", {"fields": ("tts_service", "tts_model")}),
        ("STT", {"fields": ("stt_service", "stt_model")}),
        ("Computed Limits (read-only)", {
            "fields": ("token_limit", "context_limit", "history_limit", "embed_limit", "embed_dims"),
        }),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    # Singleton UX
    def has_add_permission(self, request):
        if LLMConfig.objects.exists():
            return False
        return super().has_add_permission(request)

    def changelist_view(self, request, extra_context=None):
        qs = LLMConfig.objects.all()
        if qs.count() == 1:
            obj = qs.first()
            url = reverse(
                f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change",
                args=[obj.pk],
            )
            return HttpResponseRedirect(url)
        return super().changelist_view(request, extra_context)

    # --- actions ---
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
    bulk_resave.short_description = "💾 Bulk Save (recompute & cache)"

# =========== PROJECT CONFIG ===========
@admin.register(ProjectConfig)
class ProjectConfigAdmin(admin.ModelAdmin):
    list_display = (
        "name", "created_at", "updated_at",
        "logo_light_preview", "logo_dark_preview", "banner_preview", "favicon_preview",
    )
    readonly_fields = (
        "created_at", "updated_at",
        "logo_light_preview", "logo_dark_preview", "banner_preview", "favicon_preview",
    )
    fieldsets = (
        (None, {"fields": ("name", "description")}),
        ("Branding", {"fields": (
            "logo_light", "logo_light_preview",
            "logo_dark", "logo_dark_preview",
            "banner", "banner_preview",
            "favicon", "favicon_preview",
        )}),
        ("Footer Settings", {"fields": ("footer",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    # Singleton UX
    def has_add_permission(self, request):
        if ProjectConfig.objects.exists():
            return False
        return super().has_add_permission(request)

    def changelist_view(self, request, extra_context=None):
        qs = ProjectConfig.objects.all()
        if qs.count() == 1:
            obj = qs.first()
            url = reverse(
                f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change",
                args=[obj.pk],
            )
            return HttpResponseRedirect(url)
        return super().changelist_view(request, extra_context)

    # Image previews
    @staticmethod
    def _img_preview(field) -> SafeString:
        if not field:
            return mark_safe("<em>No image</em>")
        try:
            return mark_safe(
                f'<img src="{field.url}" '
                'style="max-height:80px;border:1px solid #ddd;padding:2px;border-radius:4px;" />'
            )
        except Exception:
            return mark_safe("<em>Unavailable</em>")

    def logo_light_preview(self, obj: ProjectConfig) -> SafeString:
        return self._img_preview(obj.logo_light)

    def logo_dark_preview(self, obj: ProjectConfig) -> SafeString:
        return self._img_preview(obj.logo_dark)

    def banner_preview(self, obj: ProjectConfig) -> SafeString:
        return self._img_preview(obj.banner)

    def favicon_preview(self, obj: ProjectConfig) -> SafeString:
        return self._img_preview(obj.favicon)

    logo_light_preview.short_description = "Logo (Light)"
    logo_dark_preview.short_description  = "Logo (Dark)"
    banner_preview.short_description = "Banner"
    favicon_preview.short_description = "Favicon"


# =========== PROJECT VIDEO ===========
@admin.register(ProjectVideo)
class ProjectVideoAdmin(admin.ModelAdmin):
    list_display = (
        "project",
        "section",
        "video_preview",
        "created_at",
        "updated_at",
    )
    readonly_fields = ("created_at", "updated_at", "video_preview")
    list_filter = ("project", "section")
    search_fields = ("project__name", "section")
    ordering = ("project", "section")

    fieldsets = (
        (None, {"fields": ("project", "section", "file", "video_preview")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    @staticmethod
    def video_preview(obj):
        if not obj.file:
            return mark_safe("<em>No video</em>")
        try:
            return mark_safe(
                f'<video src="{obj.file.url}" controls '
                'style="max-height:150px;max-width:250px;'
                'border:1px solid #ddd;padding:2px;border-radius:4px;"></video>'
            )
        except Exception:
            return mark_safe("<em>Unavailable</em>")

    video_preview.short_description = "Video Preview"