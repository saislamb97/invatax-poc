# models.py
from __future__ import annotations

from typing import ClassVar, Optional

import logging

from django.conf import settings
from django.core.cache import cache
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

# ====== external constants you already have ======
from core.constants import (
    DEFAULT_TEXT_MODEL, DEFAULT_EMBED_MODEL,
    TEXT_MODEL_CHOICES, TEXT_LIMITS,
    EMBED_MODEL_CHOICES, EMBED_LIMITS,
    DEFAULT_TEXT_LIMIT, DEFAULT_EMBED_LIMIT,
    SERVICE_CHOICES, STT_MODEL_CHOICES,
)

logger = logging.getLogger(__name__)

# ====== module-level defaults (read settings once) ======
CACHE_TTL: int = int(getattr(settings, "CACHE_TTL", 600))

# Retrieval defaults
DEF_BM25_CANDIDATES = int(getattr(settings, "BM25_CANDIDATES", 50))
DEF_KNN_K = int(getattr(settings, "KNN_K", 80))
DEF_KNN_NUM_CANDIDATES = int(getattr(settings, "KNN_NUM_CANDIDATES", 256))
DEF_HYBRID_ALPHA = float(getattr(settings, "HYBRID_ALPHA", 0.55))
DEF_RERANK_TOP_K = int(getattr(settings, "RERANK_TOP_K", 50))
DEF_FINAL_TOP_N = int(getattr(settings, "FINAL_TOP_N", 12))
DEF_ES_REQUEST_TIMEOUT = int(getattr(settings, "ES_REQUEST_TIMEOUT", 20))
DEF_RERANK_MODEL = getattr(settings, "RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")
DEF_RERANK_ENABLED = bool(getattr(settings, "RERANK_ENABLED", True))
DEF_STRUCTURE_USE_LLM = bool(getattr(settings, "STRUCTURE_USE_LLM", True))
DEF_STRUCTURE_MAX_SECTIONS = int(getattr(settings, "STRUCTURE_MAX_SECTIONS", 500))
DEF_STRUCTURE_WINDOWS_RAW = str(getattr(settings, "STRUCTURE_WINDOWS", "8000,6000,4000"))


# =========================================================
#                     Infra: Base Mixins
# =========================================================

class ActiveSingletonQuerySet(models.QuerySet):
    def active(self) -> "ActiveSingletonQuerySet":
        return self.filter(is_active=True)


class ActiveSingletonManager(models.Manager):
    def get_queryset(self) -> ActiveSingletonQuerySet:  # type: ignore[override]
        return ActiveSingletonQuerySet(self.model, using=self._db)

    def active(self) -> ActiveSingletonQuerySet:
        return self.get_queryset().active()

    def get_active(self):
        return self.active().order_by("-updated_at").first()


class CachedActiveSingletonMixin(models.Model):
    """
    Mixin for 'exactly one active row' configs with a small cache in front.
    Subclasses must define:
      - CACHE_KEY: str
    """
    CACHE_KEY: ClassVar[str]
    CACHE_TTL: ClassVar[int] = CACHE_TTL  # uses module-level default

    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    objects: ActiveSingletonManager = ActiveSingletonManager()

    class Meta:
        abstract = True
        indexes = [models.Index(fields=["is_active", "updated_at"])]
        ordering = ("-updated_at",)

    # ---------- cache helpers ----------
    @classmethod
    def _write_cache(cls, obj: "CachedActiveSingletonMixin") -> None:
        cache.set(cls.CACHE_KEY, obj, timeout=cls.CACHE_TTL)

    @classmethod
    def _delete_cache(cls) -> None:
        cache.delete(cls.CACHE_KEY)

    @classmethod
    def get_cached(cls) -> Optional["CachedActiveSingletonMixin"]:
        obj = cache.get(cls.CACHE_KEY)
        if obj and getattr(obj, "is_active", False):
            return obj  # type: ignore[return-value]
        obj = cls.objects.get_active()
        if obj:
            cls._write_cache(obj)
        return obj  # type: ignore[return-value]

    # ---------- single-active enforcement + cache refresh ----------
    def _deactivate_others_if_needed(self) -> None:
        if self.is_active:
            type(self).objects.exclude(pk=self.pk).filter(is_active=True).update(is_active=False)

    def _refresh_cache_from_db(self) -> None:
        active = type(self).objects.get_active()
        if active:
            type(self)._write_cache(active)
        else:
            type(self)._delete_cache()

    def save(self, *args, **kwargs):  # pylint: disable=arguments-differ
        with transaction.atomic():
            # allow subclasses to precompute fields
            if hasattr(self, "_pre_save_compute"):
                getattr(self, "_pre_save_compute")()  # type: ignore[misc]
            self._deactivate_others_if_needed()
            out = super().save(*args, **kwargs)
            self._refresh_cache_from_db()
            return out

    def delete(self, *args, **kwargs):
        out = super().delete(*args, **kwargs)
        self._refresh_cache_from_db()
        return out


# =========================================================
#                    LLM Configuration
# =========================================================

class LLMConfig(CachedActiveSingletonMixin):
    """
    Single active LLM configuration for the whole system.
    Stores provider + model choices for LLM, TTS, and STT.
    Exactly ONE row may have is_active=True (DB-enforced).
    """

    CACHE_KEY: ClassVar[str] = "llm_config"

    name = models.CharField(
        max_length=100,
        unique=True,
        help_text="Config name (e.g. default-openai)",
    )

    # Chat/completions (LLM provider)
    llm_service = models.CharField(
        max_length=50,
        choices=SERVICE_CHOICES,
        default="openai",
        help_text="Provider for chat completions (e.g., openai, google).",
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
    text_model = models.CharField(
        max_length=100,
        choices=TEXT_MODEL_CHOICES,
        default=DEFAULT_TEXT_MODEL,
    )
    embed_model = models.CharField(
        max_length=100,
        choices=EMBED_MODEL_CHOICES,
        default=DEFAULT_EMBED_MODEL,
    )

    # Derived limits (auto-populated on save)
    token_limit = models.PositiveIntegerField(default=0, validators=[MinValueValidator(0)])
    context_limit = models.PositiveIntegerField(default=0, validators=[MinValueValidator(0)])
    history_limit = models.PositiveIntegerField(default=0, validators=[MinValueValidator(0)])
    embed_limit = models.PositiveIntegerField(default=0, validators=[MinValueValidator(0)])
    embed_dims = models.PositiveIntegerField(default=1536, validators=[MinValueValidator(1)])

    class Meta(CachedActiveSingletonMixin.Meta):  # type: ignore[misc]
        constraints = [
            models.UniqueConstraint(
                fields=["is_active"],
                condition=Q(is_active=True),
                name="uniq_active_llm_config_global",
            )
        ]
        verbose_name = "LLM Config"
        verbose_name_plural = "LLM Configs"

    def __str__(self) -> str:
        return (
            f"{self.name} "
            f"[llm={self.text_model} | stt={self.stt_service}:{self.stt_model}]"
        )

    # --- internal: compute limits before save ---
    def _pre_save_compute(self) -> None:
        token = int(TEXT_LIMITS.get(self.text_model, DEFAULT_TEXT_LIMIT))
        self.token_limit = token
        self.context_limit = int(token * 0.75)
        self.history_limit = int(self.context_limit * 0.5)
        self.embed_limit = int(EMBED_LIMITS.get(self.embed_model, DEFAULT_EMBED_LIMIT))


# =========================================================
#                     Retrieval Configuration
# =========================================================

class RetrieveConfig(CachedActiveSingletonMixin):
    """
    Single active retrieval configuration for hybrid/BM25/KNN/reranking knobs
    and chunking/structuring parameters.
    """

    CACHE_KEY: ClassVar[str] = "retrieve_config"

    name = models.CharField(max_length=100, unique=True, default="default-retrieval")

    # Retrieval knobs
    bm25_candidates = models.PositiveIntegerField(default=DEF_BM25_CANDIDATES)
    knn_k = models.PositiveIntegerField(default=DEF_KNN_K)
    knn_num_candidates = models.PositiveIntegerField(default=DEF_KNN_NUM_CANDIDATES)
    hybrid_alpha = models.FloatField(
        default=DEF_HYBRID_ALPHA,
        validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
        help_text="0=bm25 only, 1=semantic only",
    )
    rerank_top_k = models.PositiveIntegerField(default=DEF_RERANK_TOP_K)
    final_top_n = models.PositiveIntegerField(default=DEF_FINAL_TOP_N)
    request_timeout = models.PositiveIntegerField(default=DEF_ES_REQUEST_TIMEOUT)

    rerank_model = models.CharField(
        max_length=200,
        default=DEF_RERANK_MODEL,
    )
    rerank_enabled = models.BooleanField(
        default=DEF_RERANK_ENABLED,
        help_text="If off, skip cross-encoder reranking.",
    )

    # Structure / chunking
    structure_use_llm = models.BooleanField(
        default=DEF_STRUCTURE_USE_LLM,
        help_text="If off, skip structuring via LLM.",
    )
    structure_max_sections = models.PositiveIntegerField(default=DEF_STRUCTURE_MAX_SECTIONS)

    # e.g., [8000, 6000, 4000]
    structure_windows = models.JSONField(default=list, blank=True)

    class Meta(CachedActiveSingletonMixin.Meta):  # type: ignore[misc]
        constraints = [
            models.UniqueConstraint(
                fields=["is_active"],
                condition=Q(is_active=True),
                name="uniq_active_retrieve_config_global",
            )
        ]
        verbose_name = "Retrieval Config"
        verbose_name_plural = "Retrieval Configs"

    def __str__(self) -> str:
        onoff = "on" if self.rerank_enabled else "off"
        return (
            f"{self.name} [bm25={self.bm25_candidates} knn_k={self.knn_k} "
            f"alpha={self.hybrid_alpha} topN={self.final_top_n} rerank={onoff}]"
        )

    def _pre_save_compute(self) -> None:
        """Normalize structure_windows to a list[int] if empty/misaligned."""
        if not self.structure_windows:
            raw = DEF_STRUCTURE_WINDOWS_RAW
            self.structure_windows = [
                int(x) for x in str(raw).split(",") if str(x).strip().isdigit()
            ]
        else:
            # ensure it's a list of ints
            try:
                self.structure_windows = [int(x) for x in self.structure_windows]  # type: ignore[assignment]
            except Exception as exc:  # be lenient but log
                logger.warning("Invalid structure_windows %r: %s", self.structure_windows, exc)
                self.structure_windows = []  # fall back to empty -> next save fills defaults
