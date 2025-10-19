import secrets
import json
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.admin.models import LogEntry
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.urls import path, reverse
from django.shortcuts import redirect

from user.models import User, ApiClient, ApiUser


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
# 👤 Custom User Admin
# ==========================================================
@admin.register(User)
class CustomUserAdmin(BaseUserAdmin):
    model = User
    ordering = ("-date_joined",)
    list_display = ("email", "username", "first_name", "last_name", "is_staff", "is_active")
    list_filter = ("is_staff", "is_superuser", "is_active", "country")
    search_fields = ("email", "username", "first_name", "last_name")

    fieldsets = (
        (None, {"fields": ("email", "username", "password")}),
        (
            "Personal Information",
            {
                "fields": (
                    "first_name",
                    "last_name",
                    "profile",
                    "country",
                    "company",
                    "postcode",
                    "address",
                    "website",
                )
            },
        ),
        ("Roles & Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Important Dates", {"fields": ("last_login", "date_joined")}),
    )

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "password1", "password2"),
            },
        ),
    )


# ==========================================================
# 🔑 API Client Admin (Optimized)
# ==========================================================
@admin.register(ApiClient)
class ApiClientAdmin(admin.ModelAdmin):
    """
    Manage API clients, their access keys, and allowed origins.
    Includes secure inline key regeneration.
    """

    list_display = (
        "name",
        "user",
        "public_id",
        "short_api_key",
        "is_active",
        "created_at",
        "updated_at",
    )
    list_filter = ("is_active", "created_at")
    search_fields = ("name", "user__email", "api_key", "public_id")
    readonly_fields = ("api_key_display", "public_id", "created_at", "updated_at")
    ordering = ("-created_at",)

    fieldsets = (
        (None, {"fields": ("user", "name", "description", "is_active")}),
        ("Access Configuration", {"fields": ("api_key_display", "allowed_origins")}),
        ("Metadata", {"fields": ("public_id", "created_at", "updated_at")}),
    )

    # --------------------------
    # 🧩 Custom Methods
    # --------------------------

    def short_api_key(self, obj):
        """Show a shortened API key in list view for security."""
        return f"{obj.api_key[:6]}...{obj.api_key[-4:]}" if obj.api_key else "-"
    short_api_key.short_description = "API Key"

    def api_key_display(self, obj):
        """Display the API key and a regenerate button inline."""
        if not obj or not obj.pk:
            return "-"
        regenerate_url = reverse("admin:user_apiclient_regenerate_key", args=[obj.pk])
        return format_html(
            '<div style="display:flex; align-items:center; gap:8px;">'
            '<input type="text" value="{}" readonly style="width:380px; font-family:monospace; border-radius:4px; padding:4px;" />'
            '<a class="button" href="{}" style="background:#2e6da4; color:white; padding:5px 10px; border-radius:4px;">'
            'Regenerate</a></div>',
            obj.api_key,
            regenerate_url,
        )
    api_key_display.short_description = "API Key"

    # --------------------------
    # ⚙️ Custom URL and View
    # --------------------------

    def get_urls(self):
        """Add a custom route for regenerating API keys."""
        urls = super().get_urls()
        custom_urls = [
            path(
                "<int:client_id>/regenerate-key/",
                self.admin_site.admin_view(self.regenerate_key_view),
                name="user_apiclient_regenerate_key",
            ),
        ]
        return custom_urls + urls

    def regenerate_key_view(self, request, client_id, *args, **kwargs):
        """Handle secure key regeneration directly from admin."""
        client = self.get_object(request, client_id)
        if not client:
            self.message_user(request, "API Client not found.", level=messages.ERROR)
            return redirect("..")

        new_key = secrets.token_urlsafe(32)
        client.api_key = new_key
        client.save(update_fields=["api_key"])

        self.message_user(
            request,
            format_html(
                "✅ API key for <b>{}</b> regenerated successfully.<br>"
                "<b>New key:</b> <code style='font-family:monospace;'>{}</code>",
                client.name,
                new_key,
            ),
            level=messages.SUCCESS,
        )
        return redirect(reverse("admin:user_apiclient_change", args=[client.id]))

    # --------------------------
    # 🧠 Admin Behaviors
    # --------------------------

    def has_add_permission(self, request):
        """Allow adding new clients normally."""
        return True

    def has_delete_permission(self, request, obj=None):
        """Allow deletion only for superusers."""
        return request.user.is_superuser



# ==========================================================
# ApiUser
# ==========================================================
@admin.register(ApiUser)
class ApiUserAdmin(PrettyMixin, admin.ModelAdmin):
    """Admin view for external API Users (third-party user mapping)."""

    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    list_select_related = ("api_client",)
    list_per_page = 25

    list_display = (
        "external_user_id",
        "api_client",
        "created_at",
        "is_active",
    )
    list_filter = ("api_client", "created_at", "is_active")
    search_fields = ("external_user_id", "api_client__name")

    readonly_fields = ("created_at", "updated_at")

    fieldsets = (
        (None, {"fields": ("api_client", "external_user_id", "is_active")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

# ==========================================================
# 🕵️ LogEntry Admin (Read-only)
# ==========================================================
@admin.register(LogEntry)
class LogEntryAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "content_type",
        "object_repr",
        "action_flag",
        "change_message",
        "action_time",
    )
    list_filter = ("action_flag", "content_type")
    search_fields = ("object_repr", "change_message", "user__email")
    ordering = ("-action_time",)
    readonly_fields = [f.name for f in LogEntry._meta.get_fields() if f.concrete]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
