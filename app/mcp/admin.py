# mcp/admin.py
from __future__ import annotations

from django import forms
from django.contrib import admin
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from .models import (
    WhatsAppEndpoint,
    MessengerEndpoint,
    InstagramEndpoint,
    TelegramEndpoint,
    MessageLog,
    EmailCredential,
    CalendarCredential,
    EventLog,
)


# -----------------------------
# Helpers
# -----------------------------

MASK = "••••••••••"


def _mask(value: str) -> str:
    return MASK if value else ""


class SecretPreservingForm(forms.ModelForm):
    """
    Preserves existing secret fields if the admin submits them blank.
    Set Meta.secret_fields = ("field_a", "field_b", ...)
    """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._original = {}
        if self.instance and self.instance.pk:
            for f in getattr(self._meta, "secret_fields", ()):
                self._original[f] = getattr(self.instance, f)

        # Render all secret fields as password inputs without initial
        for f in getattr(self._meta, "secret_fields", ()):
            if f in self.fields:
                self.fields[f].widget = forms.PasswordInput(render_value=False)

    def clean(self):
        cleaned = super().clean()
        for f in getattr(self._meta, "secret_fields", ()):
            val = cleaned.get(f)
            if val in (None, "") and f in self._original:
                cleaned[f] = self._original[f]  # keep old secret
        return cleaned


class BaseEndpointAdmin(admin.ModelAdmin):
    """
    Common admin behavior for endpoint models.
    """
    raw_id_fields = ("user", "agent")
    list_select_related = ("user", "agent")
    list_per_page = 50
    search_fields = (
        "name",
        "user__email",
        "user__username",
        "agent__name",
        "agent__bot_id",
    )
    list_filter = ("is_active",)

    readonly_fields = ("webhook_url_display", "created_at", "updated_at")
    fieldsets = (
        ("Ownership", {"fields": ("user", "agent", "name", "is_active")}),
        ("Webhook", {"fields": ("webhook_url_display",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="Webhook URL")
    def webhook_url_display(self, obj):
        if not obj.pk:
            return "-"
        return format_html(
            '<code style="font-size:12px;">{}</code>',
            obj.webhook_url,
        )


# -----------------------------
# Endpoint Admins
# -----------------------------

class WhatsAppEndpointForm(SecretPreservingForm):
    class Meta:
        model = WhatsAppEndpoint
        fields = "__all__"
        secret_fields = ("meta_access_token", "meta_verify_token")  # app_secret not stored; token+verify are sensitive


@admin.register(WhatsAppEndpoint)
class WhatsAppEndpointAdmin(BaseEndpointAdmin):
    form = WhatsAppEndpointForm
    list_display = ("name", "user", "agent", "is_active", "meta_phone_id", "meta_api_version")
    fieldsets = (
        ("Ownership", {"fields": ("user", "agent", "name", "is_active")}),
        ("WhatsApp (Meta Cloud)", {
            "fields": (
                "meta_access_token",
                "meta_phone_id",
                "meta_verify_token",
                "meta_api_version",
            )
        }),
        ("Webhook", {"fields": ("webhook_url_display",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


class MessengerEndpointForm(SecretPreservingForm):
    class Meta:
        model = MessengerEndpoint
        fields = "__all__"
        secret_fields = ("meta_access_token", "meta_verify_token")


@admin.register(MessengerEndpoint)
class MessengerEndpointAdmin(BaseEndpointAdmin):
    form = MessengerEndpointForm
    list_display = ("name", "user", "agent", "is_active", "meta_page_id", "meta_api_version")
    fieldsets = (
        ("Ownership", {"fields": ("user", "agent", "name", "is_active")}),
        ("Messenger (Meta)", {
            "fields": (
                "meta_access_token",
                "meta_page_id",
                "meta_verify_token",
                "meta_api_version",
            )
        }),
        ("Webhook", {"fields": ("webhook_url_display",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


class InstagramEndpointForm(SecretPreservingForm):
    class Meta:
        model = InstagramEndpoint
        fields = "__all__"
        secret_fields = ("meta_access_token", "meta_verify_token")


@admin.register(InstagramEndpoint)
class InstagramEndpointAdmin(BaseEndpointAdmin):
    form = InstagramEndpointForm
    list_display = ("name", "user", "agent", "is_active", "meta_page_id", "instagram_business_id", "meta_api_version")
    fieldsets = (
        ("Ownership", {"fields": ("user", "agent", "name", "is_active")}),
        ("Instagram (Meta)", {
            "fields": (
                "meta_access_token",
                "meta_page_id",
                "instagram_business_id",
                "meta_verify_token",
                "meta_api_version",
            )
        }),
        ("Webhook", {"fields": ("webhook_url_display",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


class TelegramEndpointForm(SecretPreservingForm):
    class Meta:
        model = TelegramEndpoint
        fields = "__all__"
        secret_fields = ("telegram_bot_token", "telegram_webhook_secret")


@admin.register(TelegramEndpoint)
class TelegramEndpointAdmin(BaseEndpointAdmin):
    form = TelegramEndpointForm
    list_display = ("name", "user", "agent", "is_active")
    fieldsets = (
        ("Ownership", {"fields": ("user", "agent", "name", "is_active")}),
        ("Telegram", {
            "fields": (
                "telegram_bot_token",
                "telegram_webhook_secret",
            )
        }),
        ("Webhook", {"fields": ("webhook_url_display",)}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


# -----------------------------
# Messaging Logs
# -----------------------------

@admin.register(MessageLog)
class MessageLogAdmin(admin.ModelAdmin):
    raw_id_fields = ("user", "agent")
    list_select_related = ("user", "agent")
    list_display = ("created_at", "service", "direction", "sender", "recipient", "bot_id", "short_text")
    list_filter = ("service", "direction")
    search_fields = ("sender", "recipient", "external_id", "text", "bot_id")
    readonly_fields = ("user", "agent", "service", "bot_id", "direction", "external_id", "sender", "recipient", "text", "payload", "created_at", "updated_at")
    ordering = ("-created_at",)

    @admin.display(description="Text")
    def short_text(self, obj):
        t = (obj.text or "").strip()
        return (t[:80] + "…") if len(t) > 80 else t


# -----------------------------
# Email Credential
# -----------------------------

class EmailCredentialForm(SecretPreservingForm):
    class Meta:
        model = EmailCredential
        fields = "__all__"
        secret_fields = ("access_token", "refresh_token", "smtp_password")


@admin.register(EmailCredential)
class EmailCredentialAdmin(admin.ModelAdmin):
    raw_id_fields = ("user", "agent")
    list_select_related = ("user", "agent")
    list_display = ("provider", "account_email", "user", "agent", "is_active")
    list_filter = ("provider", "is_active")
    search_fields = ("account_email", "user__email", "user__username", "agent__name", "agent__bot_id")
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        ("Ownership", {"fields": ("user", "agent", "provider", "account_email", "is_active")}),
        ("API Tokens (Gmail/Graph)", {"fields": ("access_token", "refresh_token", "token_expires_at")}),
        ("SMTP", {"classes": ("collapse",), "fields": ("smtp_host", "smtp_port", "smtp_username", "smtp_password", "smtp_use_tls")}),
        ("Defaults", {"classes": ("collapse",), "fields": ("from_name", "reply_to")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


# -----------------------------
# Calendar Credential
# -----------------------------

class CalendarCredentialForm(SecretPreservingForm):
    class Meta:
        model = CalendarCredential
        fields = "__all__"
        secret_fields = ("access_token", "refresh_token")


@admin.register(CalendarCredential)
class CalendarCredentialAdmin(admin.ModelAdmin):
    raw_id_fields = ("user", "agent", "email_credential")
    list_select_related = ("user", "agent", "email_credential")
    list_display = ("provider", "account_email", "user", "agent", "is_active", "timezone", "default_calendar_id")
    list_filter = ("provider", "is_active", "timezone")
    search_fields = ("account_email", "user__email", "user__username", "agent__name", "agent__bot_id", "default_calendar_id")
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        ("Ownership", {"fields": ("user", "agent", "provider", "account_email", "is_active")}),
        ("OAuth (Google/Microsoft)", {"fields": ("access_token", "refresh_token", "token_expires_at")}),
        ("Defaults", {"fields": ("timezone", "default_calendar_id", "send_updates") if hasattr(CalendarCredential, "send_updates") else ("timezone", "default_calendar_id")}),
        ("Apple ICS", {"classes": ("collapse",), "fields": ("ics_sender_email", "email_credential")}),
        ("Timestamps", {"fields": ("created_at", "updated_at")}),
    )


# -----------------------------
# Event Log
# -----------------------------

@admin.register(EventLog)
class EventLogAdmin(admin.ModelAdmin):
    raw_id_fields = ("user", "agent", "credential")
    list_select_related = ("user", "agent", "credential")
    list_display = ("created_at", "operation", "summary", "provider", "account_email", "start_utc", "end_utc")
    list_filter = ("operation", "credential__provider")
    search_fields = ("summary", "external_event_id", "credential__account_email", "user__email", "agent__name", "agent__bot_id")
    readonly_fields = (
        "user",
        "agent",
        "credential",
        "operation",
        "external_event_id",
        "summary",
        "description",
        "location",
        "attendees",
        "payload",
        "created_at",
        "updated_at",
    )
    ordering = ("-created_at",)

    @admin.display(description="Provider")
    def provider(self, obj):
        return obj.credential.get_provider_display()

    @admin.display(description="Account")
    def account_email(self, obj):
        return obj.credential.account_email
