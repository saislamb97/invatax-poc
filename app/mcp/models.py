from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from mcp.choices import (
    CAL_PROVIDER_CHOICES,
    EMAIL_PROVIDER_CHOICES,
    DEFAULT_META_API_VERSION,
    EncryptedTextField,
)
from agent.models import Agent
from user.models import User


# ------------------------------------------------
# Base mixins
# ------------------------------------------------

class TimeStamped(models.Model):
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        abstract = True
        ordering = ("-created_at",)


class ChannelBase(TimeStamped):
    """
    Base for WhatsApp / Messenger / Instagram / Telegram endpoints.
    Webhook uses settings.BASE_URL + agent.bot_id.
    """
    user  = models.ForeignKey(User,  on_delete=models.CASCADE, related_name="%(app_label)s_%(class)s")
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="%(app_label)s_%(class)s")

    name      = models.CharField(max_length=200, help_text="Friendly name (e.g., WA #1)")
    is_active = models.BooleanField(default=True)

    class Meta:
        abstract = True
        indexes = [models.Index(fields=["is_active"]), models.Index(fields=["user", "agent"])]

    _webhook_slug: str = ""  # set by subclasses

    @property
    def webhook_url(self) -> str:
        base = getattr(settings, "BASE_URL", "http://127.0.0.1:8000").rstrip("/")
        return f"{base}/mcp/{self._webhook_slug}/{self.agent.bot_id}/"


# ------------------------------------------------
# Endpoints (separate per service; only essential fields)
# ------------------------------------------------

class WhatsAppEndpoint(ChannelBase):
    _webhook_slug = "whatsapp"
    meta_access_token = EncryptedTextField(blank=True, default="")
    meta_phone_id     = models.CharField(max_length=200, blank=True, default="")
    meta_verify_token = models.CharField(max_length=200, blank=True, default="")
    meta_api_version  = models.CharField(max_length=20, blank=True, default=DEFAULT_META_API_VERSION)

    class Meta(ChannelBase.Meta):
        verbose_name = "WhatsApp Endpoint"
        unique_together = [("user", "agent", "name")]

    def clean(self):
        super().clean()
        if self.is_active:
            if not self.meta_access_token.strip(): raise ValidationError({"meta_access_token": "Required."})
            if not self.meta_verify_token.strip(): raise ValidationError({"meta_verify_token": "Required."})
            if not self.meta_phone_id.strip():     raise ValidationError({"meta_phone_id": "Required."})

    def __str__(self): return f"WhatsApp – {self.name}"


class MessengerEndpoint(ChannelBase):
    _webhook_slug = "messenger"
    meta_access_token = EncryptedTextField(blank=True, default="")
    meta_page_id      = models.CharField(max_length=200, blank=True, default="")
    meta_verify_token = models.CharField(max_length=200, blank=True, default="")
    meta_api_version  = models.CharField(max_length=20, blank=True, default=DEFAULT_META_API_VERSION)

    class Meta(ChannelBase.Meta):
        verbose_name = "Messenger Endpoint"
        unique_together = [("user", "agent", "name")]

    def clean(self):
        super().clean()
        if self.is_active:
            if not self.meta_access_token.strip(): raise ValidationError({"meta_access_token": "Required."})
            if not self.meta_verify_token.strip(): raise ValidationError({"meta_verify_token": "Required."})
            if not self.meta_page_id.strip():      raise ValidationError({"meta_page_id": "Required."})

    def __str__(self): return f"Messenger – {self.name}"


class InstagramEndpoint(ChannelBase):
    _webhook_slug = "instagram"
    meta_access_token       = EncryptedTextField(blank=True, default="")
    meta_page_id            = models.CharField(max_length=200, blank=True, default="")
    instagram_business_id   = models.CharField(max_length=200, blank=True, default="")
    meta_verify_token       = models.CharField(max_length=200, blank=True, default="")
    meta_api_version        = models.CharField(max_length=20, blank=True, default=DEFAULT_META_API_VERSION)

    class Meta(ChannelBase.Meta):
        verbose_name = "Instagram Endpoint"
        unique_together = [("user", "agent", "name")]

    def clean(self):
        super().clean()
        if self.is_active:
            if not self.meta_access_token.strip(): raise ValidationError({"meta_access_token": "Required."})
            if not self.meta_verify_token.strip(): raise ValidationError({"meta_verify_token": "Required."})
            if not self.meta_page_id.strip():      raise ValidationError({"meta_page_id": "Required."})

    def __str__(self): return f"Instagram – {self.name}"


class TelegramEndpoint(ChannelBase):
    _webhook_slug = "telegram"
    telegram_bot_token   = EncryptedTextField(blank=True, default="")
    telegram_webhook_secret = models.CharField(max_length=100, blank=True, default="")

    class Meta(ChannelBase.Meta):
        verbose_name = "Telegram Endpoint"
        unique_together = [("user", "agent", "name")]

    def clean(self):
        super().clean()
        if self.is_active and not self.telegram_bot_token.strip():
            raise ValidationError({"telegram_bot_token": "Required."})

    def __str__(self): return f"Telegram – {self.name}"


# ------------------------------------------------
# Logging
# ------------------------------------------------

class MessageLog(TimeStamped):
    DIRECTION = (("in", "Inbound"), ("out", "Outbound"))
    SERVICE   = (("whatsapp","WhatsApp"), ("messenger","Messenger"), ("instagram","Instagram"), ("telegram","Telegram"))

    user    = models.ForeignKey(User,  on_delete=models.CASCADE, related_name="mcp_message_logs")
    agent   = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="mcp_message_logs")
    service = models.CharField(max_length=16, choices=SERVICE)
    bot_id  = models.CharField(max_length=64, help_text="agent.bot_id used in webhook route")
    direction   = models.CharField(max_length=5, choices=DIRECTION)

    external_id = models.CharField(max_length=200, blank=True, default="", help_text="Provider message id")
    sender      = models.CharField(max_length=200, blank=True, default="")
    recipient   = models.CharField(max_length=200, blank=True, default="")
    text        = models.TextField(blank=True, default="")
    payload     = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["service", "bot_id", "created_at"]),
            models.Index(fields=["direction"]),
            models.Index(fields=["sender"]),
            models.Index(fields=["recipient"]),
        ]
        ordering = ("-created_at",)

    def __str__(self): return f"[{self.direction}] {self.service} {self.created_at:%Y-%m-%d %H:%M}"


# ------------------------------------------------
# Email credentials (send mail as the user)
# ------------------------------------------------

class EmailCredential(TimeStamped):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="mcp_email_credentials")
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="mcp_email_credentials")

    provider      = models.CharField(max_length=32, choices=EMAIL_PROVIDER_CHOICES)
    account_email = models.EmailField()

    # API providers
    access_token    = EncryptedTextField(blank=True, default="")
    refresh_token   = EncryptedTextField(blank=True, default="")
    token_expires_at= models.DateTimeField(null=True, blank=True)

    # SMTP
    smtp_host     = models.CharField(max_length=255, blank=True, default="")
    smtp_port     = models.PositiveIntegerField(default=587)
    smtp_username = models.CharField(max_length=255, blank=True, default="")
    smtp_password = EncryptedTextField(blank=True, default="")
    smtp_use_tls  = models.BooleanField(default=True)

    # optional defaults
    from_name = models.CharField(max_length=255, blank=True, default="")
    reply_to  = models.EmailField(blank=True, default="")

    is_active = models.BooleanField(default=True)

    class Meta:
        indexes = [
            models.Index(fields=["provider", "account_email"]),
            models.Index(fields=["user", "agent", "provider"]),
        ]
        unique_together = [("user", "agent", "provider", "account_email")]
        ordering = ("-created_at",)

    def __str__(self): return f"{self.get_provider_display()} ({self.account_email})"

    def clean(self):
        super().clean()
        if self.provider == "smtp":
            if not (self.smtp_host and self.smtp_username and self.smtp_password):
                raise ValidationError("smtp_host, smtp_username, smtp_password are required for SMTP.")
        else:
            if not self.access_token.strip():
                raise ValidationError({"access_token": "Access token required for API providers."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


# ------------------------------------------------
# Calendar credentials (create/update events)
# ------------------------------------------------

class CalendarCredential(TimeStamped):
    """
    Google/Microsoft use OAuth tokens.
    Apple uses ICS (email_credential or ics_sender_email).
    """
    user  = models.ForeignKey(User,  on_delete=models.CASCADE, related_name="mcp_calendar_credentials")
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="mcp_calendar_credentials")

    provider      = models.CharField(max_length=32, choices=CAL_PROVIDER_CHOICES)
    account_email = models.EmailField()

    # OAuth (Google/Microsoft)
    access_token     = EncryptedTextField(blank=True, default="")
    refresh_token    = EncryptedTextField(blank=True, default="")
    token_expires_at = models.DateTimeField(null=True, blank=True)

    # Defaults for event creation
    timezone            = models.CharField(max_length=64, default="UTC")
    default_calendar_id = models.CharField(max_length=255, blank=True, default="")  # e.g. 'primary' or MS GUID

    # Apple ICS
    ics_sender_email = models.EmailField(blank=True, default="")
    email_credential = models.ForeignKey(
        EmailCredential, null=True, blank=True, on_delete=models.SET_NULL, related_name="calendar_credentials"
    )

    is_active = models.BooleanField(default=True)

    class Meta:
        indexes = [
            models.Index(fields=["provider", "account_email"]),
            models.Index(fields=["user", "agent", "provider"]),
        ]
        unique_together = [("user", "agent", "provider", "account_email")]
        ordering = ("-created_at",)

    def __str__(self): return f"{self.get_provider_display()} ({self.account_email})"

    def clean(self):
        super().clean()
        if self.provider in {"google", "microsoft"} and not self.access_token.strip():
            raise ValidationError({"access_token": f"Access token required for {self.provider}."})
        if self.provider == "apple_ics" and not (self.ics_sender_email or self.email_credential_id):
            raise ValidationError("Provide ics_sender_email or link an EmailCredential to send ICS.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


# ------------------------------------------------
# Event logs (minimal but complete)
# ------------------------------------------------

class EventLog(TimeStamped):
    OP = (("create","Create"), ("update","Update"))

    user       = models.ForeignKey(User,  on_delete=models.CASCADE, related_name="mcp_event_logs")
    agent      = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="mcp_event_logs")
    credential = models.ForeignKey(CalendarCredential, on_delete=models.CASCADE, related_name="event_logs")

    operation        = models.CharField(max_length=16, choices=OP)
    external_event_id= models.CharField(max_length=255, blank=True, default="")
    summary          = models.CharField(max_length=255)
    description      = models.TextField(blank=True, default="")
    location         = models.CharField(max_length=255, blank=True, default="")
    start_utc        = models.DateTimeField()
    end_utc          = models.DateTimeField()
    attendees        = models.JSONField(default=list, blank=True)  # list of emails
    payload          = models.JSONField(default=dict, blank=True)  # provider response

    class Meta:
        indexes = [
            models.Index(fields=["credential", "operation", "created_at"]),
            models.Index(fields=["external_event_id"]),
        ]
        ordering = ("-created_at",)

    def __str__(self): return f"{self.get_operation_display()} {self.summary} ({self.credential.provider})"

    def clean(self):
        super().clean()
        if self.end_utc <= self.start_utc:
            raise ValidationError({"end_utc": "end_utc must be after start_utc."})

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)
