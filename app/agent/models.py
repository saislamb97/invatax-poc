# agent/models.py
from __future__ import annotations

import uuid
import logging
from typing import Optional
from django.core.exceptions import ValidationError
from django.conf import settings
from django.core.cache import cache
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

from agent.utils import (
    agent_desktop_upload_path,
    agent_mobile_upload_path,
    agent_upload_path,
    avatar_upload_path,
    voice_upload_path,
    default_selected_thumbnail,
    default_headerbg,
)
from core.constants import (
    SERVICE_CHOICES,
    CATEGORY_CHOICES,
    GENDER_CHOICES,
    ALL_VOICE_CHOICES,
    default_agent_websites,
)
from mcp.tools.choices import AGENT_TOOL_CHOICES, default_agent_tools
from user.models import User

logger = logging.getLogger(__name__)
CACHE_TTL = int(getattr(settings, "CACHE_TTL", 600))

def validate_tools(value):
    """Ensure each tool is one of the allowed choices."""
    valid_choices = [c[0] for c in AGENT_TOOL_CHOICES]
    invalid = [v for v in value if v not in valid_choices]
    if invalid:
        raise ValidationError(f"Invalid tools: {', '.join(invalid)}")

# -----------------------------
# Cache helper
# -----------------------------
def _ck(*parts: Optional[object]) -> str:
    return ":".join(str(p) for p in parts if p is not None)


class CacheMixin(models.Model):
    class Meta:
        abstract = True

    def cache_write(self) -> None:
        cache.set(self.cache_key, self, timeout=CACHE_TTL)

    def cache_delete(self) -> None:
        cache.delete(self.cache_key)

    def save(self, *args, **kwargs):
        out = super().save(*args, **kwargs)
        self.cache_write()
        return out

    def delete(self, *args, **kwargs):
        self.cache_delete()
        return super().delete(*args, **kwargs)


# -----------------------------
# Voice
# -----------------------------
class Voice(CacheMixin, models.Model):
    name = models.CharField(max_length=255, unique=True)
    service = models.CharField(
        max_length=150,
        choices=SERVICE_CHOICES,
        default="gtts",
        help_text="TTS provider (e.g., gtts, elevenlabs, openai).",
    )
    voice_id = models.CharField(
        max_length=255,
        choices=ALL_VOICE_CHOICES,
        default="gtts::en@com",
        help_text="Voice ID with service prefix (e.g. gtts::en@com, openai::alloy).",
    )
    gender = models.CharField(
        max_length=150,
        choices=GENDER_CHOICES,
        default="female",
        help_text="Voice gender",
    )
    preview = models.FileField(upload_to=voice_upload_path, max_length=250, blank=True, null=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["service", "gender"])]
        verbose_name = "Voice"
        verbose_name_plural = "Voices"

    def __str__(self) -> str:
        return self.name

    @property
    def cache_key(self) -> str:
        return _ck("voice", self.pk)


# -----------------------------
# Avatar
# -----------------------------
class Avatar(CacheMixin, models.Model):
    name = models.CharField(max_length=255, unique=True)
    datafile = models.FileField(upload_to=avatar_upload_path, max_length=250)
    frameworkfile = models.FileField(upload_to=avatar_upload_path, max_length=250)
    wasmfile = models.FileField(upload_to=avatar_upload_path, max_length=250)
    thumbnail = models.ImageField(upload_to=avatar_upload_path, max_length=250, blank=True, null=True)

    gender = models.CharField(max_length=50, choices=GENDER_CHOICES, default="male")
    category = models.CharField(max_length=50, choices=CATEGORY_CHOICES, default="business")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=["gender", "category"])]
        verbose_name = "Avatar"
        verbose_name_plural = "Avatars"

    def __str__(self) -> str:
        return self.name

    @property
    def cache_key(self) -> str:
        return _ck("avatar", self.pk)


# -----------------------------
# Agent
# -----------------------------
class Agent(CacheMixin, models.Model):
    # tenancy
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="agents")
    bot_id = models.UUIDField(default=uuid.uuid4, unique=True, db_index=True)

    avatar = models.ForeignKey(Avatar, on_delete=models.SET_NULL, null=True, blank=True, related_name="agents")
    voice = models.ForeignKey(Voice, on_delete=models.SET_NULL, null=True, related_name="agents")

    name = models.CharField(max_length=250)
    company = models.CharField(max_length=255, blank=True)
    welcome = models.TextField(max_length=500, blank=True)
    persona = models.TextField(max_length=500, blank=True)
    role = models.TextField(max_length=500, blank=True)
    prompt = models.TextField(max_length=1000, blank=True)

    # ✅ tools & websites — now MySQL compatible
    tools = models.JSONField(
        default=default_agent_tools,
        blank=True,
        validators=[validate_tools],
        help_text="List of tool identifiers from AGENT_TOOL_CHOICES.",
    )
    websites = models.JSONField(default=default_agent_websites, blank=True)

    # lifecycle
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "is_active"]),
            models.Index(fields=["created_at"]),
        ]
        verbose_name = "Agent"
        verbose_name_plural = "Agents"

    def __str__(self) -> str:
        return self.name

    @property
    def cache_key(self) -> str:
        return _ck("agent", str(self.bot_id))
    
    def clean(self):
        """Ensure agent always has a voice."""
        if not self.voice:
            first_voice = Voice.objects.first()
            if first_voice:
                self.voice = first_voice
            else:
                raise ValidationError("No Voice available. Please create a Voice before creating an Agent.")

    def save(self, *args, **kwargs):
        # call clean before save to enforce rule
        self.clean()
        return super().save(*args, **kwargs)

# -----------------------------
# AgentAppearance
# -----------------------------
HEX_COLOR = RegexValidator(
    regex=r"^#[0-9A-Fa-f]{6}$",
    message="Must be a hex color like #aabbcc.",
)

AGENT_TOGGLE_KEYS = ("attachment", "brandinglogo", "minimizeview", "showemoji")

def default_agent_toggles():
    return {k: True for k in AGENT_TOGGLE_KEYS}

class AgentAppearance(models.Model):
    agent = models.OneToOneField(Agent, on_delete=models.CASCADE, related_name="appearance")

    # media
    thumbnail = models.ImageField(upload_to=agent_upload_path, max_length=250, blank=True, null=True)
    selected_thumbnail = models.CharField(max_length=255, blank=True, default=default_selected_thumbnail)
    desktop = models.ImageField(upload_to=agent_desktop_upload_path, blank=True, null=True)
    mobile = models.ImageField(upload_to=agent_mobile_upload_path, blank=True, null=True)

    # theme
    header_bg = models.JSONField(default=default_headerbg)
    header_text = models.CharField(max_length=7, validators=[HEX_COLOR], default="#f9fafb")
    agent_bubble = models.CharField(max_length=7, validators=[HEX_COLOR], default="#3b82f6")
    user_bubble = models.CharField(max_length=7, validators=[HEX_COLOR], default="#3b82f6")
    agent_text = models.CharField(max_length=7, validators=[HEX_COLOR], default="#f9fafb")
    user_text = models.CharField(max_length=7, validators=[HEX_COLOR], default="#111827")

    toggles = models.JSONField(default=default_agent_toggles, blank=True)

    def __str__(self) -> str:
        return f"Appearance for {self.agent.name}"

    @property
    def header_css(self) -> str:
        """Convenience: compute CSS gradient/solid from header_bg JSON."""
        try:
            style = self.header_bg or {}
            if style.get("mode") == "gradient":
                g = style.get("gradient", {}) or {}
                gtype = (g.get("type") or "linear").lower()
                angle = g.get("angle", 90)
                stops = g.get("stops") or []
                stops_str = ", ".join(
                    f"{s.get('color','#3b82f6')} {int(s.get('pos',0))}%" for s in stops
                )
                return f"conic-gradient({stops_str})" if gtype == "conic" else f"linear-gradient({angle}deg, {stops_str})"
            return style.get("solid") or "#3b82f6"
        except Exception:
            return "#3b82f6"
