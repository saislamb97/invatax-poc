# core/models.py
import os
# from __future__ import annotations

import logging

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from core.utils import default_footer, project_asset_upload_path, project_video_upload_path
from core.constants import (
    DEFAULT_TEXT_MODEL, DEFAULT_EMBED_MODEL,
    TEXT_MODEL_CHOICES, TEXT_LIMITS,
    EMBED_MODEL_CHOICES, EMBED_LIMITS,
    DEFAULT_TEXT_LIMIT, DEFAULT_EMBED_LIMIT,
    SERVICE_CHOICES, TTS_MODEL_CHOICES, STT_MODEL_CHOICES
)

logger = logging.getLogger(__name__)

CACHE_TTL         = getattr(settings, "CACHE_TTL", 600)
PROJECT_CACHE_KEY = "project_config"
LLM_CACHE_KEY     = "llm_config"
PROJECT_VIDEO_CACHE_KEY = "project_videos:project:{project_id}"

# ===========================
#        LLM Configuration
# ===========================
class LLMConfig(models.Model):
    """
    Single active LLM configuration for the whole system.
    Stores provider + model choices for LLM, TTS, and STT.
    Exactly ONE row may have is_active=True (DB-enforced).
    """

    name = models.CharField(
        max_length=100,
        unique=True,
        help_text="Config name (e.g. default-openai)",
    )

    # Chat/completions (LLM)
    llm_service = models.CharField(
        max_length=50,
        choices=SERVICE_CHOICES,
        default="openai",
        help_text="Provider for chat completions (e.g., openai, google).",
    )

    # TTS (text -> speech)
    tts_service = models.CharField(
        max_length=50,
        choices=SERVICE_CHOICES,
        default="gtts",
        help_text="Provider for TTS (e.g., gtts, elevenlabs, openai).",
    )
    tts_model = models.CharField(
        max_length=100,
        choices=TTS_MODEL_CHOICES,
        default="gtts",
        help_text="TTS model id (e.g., gtts, eleven-multilingual-v2, tts-1).",
    )

    # STT (speech -> text)
    stt_service = models.CharField(
        max_length=50,
        choices=SERVICE_CHOICES,
        default="openai",
        help_text="Provider for STT (e.g., openai, google).",
    )
    stt_model = models.CharField(
        max_length=100,
        choices=STT_MODEL_CHOICES,
        default="whisper-1",
        help_text="STT model id (e.g., whisper-1, gpt-4o-transcribe).",
    )

    # LLM / embedding models
    text_model  = models.CharField(max_length=100, choices=TEXT_MODEL_CHOICES,  default=DEFAULT_TEXT_MODEL)
    embed_model = models.CharField(max_length=100, choices=EMBED_MODEL_CHOICES, default=DEFAULT_EMBED_MODEL)

    # Derived limits (auto-populated on save)
    token_limit  = models.PositiveIntegerField(default=0)
    context_limit = models.PositiveIntegerField(default=0)
    history_limit = models.PositiveIntegerField(default=0)
    embed_limit   = models.PositiveIntegerField(default=0)
    embed_dims    = models.PositiveIntegerField(default=1536)

    is_active  = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=["is_active", "updated_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["is_active"],
                condition=Q(is_active=True),
                name="uniq_active_llm_config_global",
            )
        ]

    def __str__(self) -> str:
        return (
            f"{self.name} "
            f"[llm={self.text_model} | "
            f"tts={self.tts_service}:{self.tts_model} | "
            f"stt={self.stt_service}:{self.stt_model}]"
        )

    # ----- Cache helpers (global single key) -----
    @staticmethod
    def _write_cache(obj: "LLMConfig") -> None:
        cache.set(LLM_CACHE_KEY, obj, timeout=CACHE_TTL)

    @staticmethod
    def _delete_cache() -> None:
        cache.delete(LLM_CACHE_KEY)

    def save(self, *args, **kwargs):
        # compute limits based on model selections
        self.token_limit   = TEXT_LIMITS.get(self.text_model, DEFAULT_TEXT_LIMIT)
        self.context_limit = int(self.token_limit * 0.75)
        self.history_limit = int(self.context_limit * 0.5)
        self.embed_limit   = EMBED_LIMITS.get(self.embed_model, DEFAULT_EMBED_LIMIT)

        with transaction.atomic():
            if self.is_active:
                LLMConfig.objects.exclude(pk=self.pk).filter(is_active=True).update(is_active=False)

            out = super().save(*args, **kwargs)

            # Cache the most-recent active
            active = (
                LLMConfig.objects.filter(is_active=True)
                .order_by("-updated_at")
                .first()
            )
            if active:
                LLMConfig._write_cache(active)
            else:
                LLMConfig._delete_cache()
            return out

    def delete(self, *args, **kwargs):
        out = super().delete(*args, **kwargs)
        active = (
            LLMConfig.objects.filter(is_active=True)
            .order_by("-updated_at")
            .first()
        )
        if active:
            LLMConfig._write_cache(active)
        else:
            LLMConfig._delete_cache()
        return out

    @classmethod
    def get_cached(cls) -> "LLMConfig | None":
        obj: LLMConfig | None = cache.get(LLM_CACHE_KEY)
        if obj and obj.is_active:
            return obj
        obj = (
            cls.objects.filter(is_active=True)
            .order_by("-updated_at")
            .first()
        )
        if obj:
            cls._write_cache(obj)
        return obj


# ===========================
#      Project Config
# ===========================
class ProjectConfig(models.Model):
    """
    Singleton site/project configuration.
    Use ProjectConfig.get_cached() for fast reads.
    """
    name        = models.CharField(max_length=100, default="Team AI")
    description = models.CharField(max_length=255, default="Team AI System")

    # Images
    # Theme-specific logos
    logo_light = models.ImageField(
        upload_to=project_asset_upload_path, blank=True, null=True,
        help_text="Logo for light theme (dark text on light bg)"
    )
    logo_dark = models.ImageField(
        upload_to=project_asset_upload_path, blank=True, null=True,
        help_text="Logo for dark theme (light text on dark bg)"
    )
    
    banner  = models.ImageField(upload_to=project_asset_upload_path, blank=True, null=True)
    favicon = models.ImageField(upload_to=project_asset_upload_path, blank=True, null=True)
    
    footer = models.JSONField(default=default_footer, blank=True, help_text="Footer settings")

    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Project Config"
        verbose_name_plural = "Project Configs"

    def __str__(self) -> str:
        return self.name

    # ----- Singleton guard -----
    def clean(self):
        if not self.pk and ProjectConfig.objects.exists():
            raise ValidationError("Only one ProjectConfig instance is allowed.")

    # ----- Cache helpers -----
    @classmethod
    def get_cached(cls) -> "ProjectConfig | None":
        obj: ProjectConfig | None = cache.get(PROJECT_CACHE_KEY)
        if obj is not None:
            return obj
        obj = cls.objects.first()
        if obj:
            cache.set(PROJECT_CACHE_KEY, obj, timeout=CACHE_TTL)
        return obj

    def _write_cache(self) -> None:
        cache.set(PROJECT_CACHE_KEY, self, timeout=CACHE_TTL)

    def _delete_cache(self) -> None:
        cache.delete(PROJECT_CACHE_KEY)

    # ----- Save/Delete overrides -----
    def save(self, *args, **kwargs):
        self.full_clean()
        out = super().save(*args, **kwargs)
        self._write_cache()
        return out

    def delete(self, *args, **kwargs):
        out = super().delete(*args, **kwargs)
        self._delete_cache()
        return out
    

# ===========================
#      Project Video
# ===========================
class ProjectVideo(models.Model):
    """
    Per-section help videos attached to ProjectConfig.
    Each section can have one video (replaces old automatically).
    """

    SECTION_CHOICES = [
        ("create_agent", "Create Agent"),
        ("agent_profile", "Agent Profile"),
        ("role", "Role & Responsibilities"),
        ("personality", "Personality"),
        ("memory", "Agent Memory"),
        ("connections", "Connections"),
        ("emails_calendar", "Emails & Calendar"),
        ("appearance", "Appearance"),
        # ✅ You can safely add more later (e.g., ("analytics", "Analytics Help"))
    ]

    project = models.ForeignKey(
        ProjectConfig,
        on_delete=models.CASCADE,
        related_name="project_videos"
    )
    section = models.CharField(max_length=50, choices=SECTION_CHOICES, db_index=True)
    file = models.FileField(upload_to=project_video_upload_path)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("project", "section")
        verbose_name = "Project Video"
        verbose_name_plural = "Project Videos"
        ordering = ["section", "-updated_at"]

    def __str__(self):
        return f"{self.get_section_display()} video"

    # ----- Validation guard -----
    def clean(self):
        if not self.pk and ProjectVideo.objects.filter(
            project=self.project, section=self.section
        ).exists():
            raise ValidationError(
                f"A video for '{self.get_section_display()}' already exists."
            )

    # ----- Cache helpers -----
    @classmethod
    def get_cached(cls, project_id: int) -> dict[str, str]:
        """
        Return cached {section: file_url} for the given project.
        """
        cache_key = PROJECT_VIDEO_CACHE_KEY.format(project_id=project_id)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        data = {}
        for vid in cls.objects.filter(project_id=project_id):
            if vid.file:
                data[vid.section] = vid.file.url

        cache.set(cache_key, data, timeout=CACHE_TTL)
        return data

    def _write_cache(self) -> None:
        cache.delete(PROJECT_VIDEO_CACHE_KEY.format(project_id=self.project_id))
        self.get_cached(self.project_id)

    def _delete_cache(self) -> None:
        cache.delete(PROJECT_VIDEO_CACHE_KEY.format(project_id=self.project_id))

    # ----- Save/Delete overrides -----
    def save(self, *args, **kwargs):
        existing = ProjectVideo.objects.filter(
            project=self.project,
            section=self.section
        ).exclude(pk=self.pk).first()

        # If there's an old video for this section → delete it and its file
        if existing:
            if existing.file and os.path.isfile(existing.file.path):
                try:
                    os.remove(existing.file.path)
                except Exception as e:
                    logger.warning(f"Failed to remove old project video: {e}")
            existing.delete()

        out = super().save(*args, **kwargs)
        self._write_cache()
        return out

    def delete(self, *args, **kwargs):
        if self.file and os.path.isfile(self.file.path):
            try:
                os.remove(self.file.path)
            except Exception as e:
                logger.warning(f"Failed to delete project video file: {e}")
        out = super().delete(*args, **kwargs)
        self._delete_cache()
        return out