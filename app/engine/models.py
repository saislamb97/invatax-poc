# engine/models.py
from __future__ import annotations

import logging

from django.conf import settings
from django.core.cache import cache
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

# ----- Cache keys (add alongside your existing keys) -----
RETRIEVE_CONFIG_CACHE_KEY  = "retrieve_config"
CACHE_TTL                  = getattr(settings, "CACHE_TTL", 600)

# ===========================
#       Retrieval Config
# ===========================
class RetrieveConfig(models.Model):
    """
    Single active retrieval configuration for hybrid/BM25/KNN/reranking knobs
    and chunking/structuring parameters.
    """
    name = models.CharField(max_length=100, unique=True, default="default-retrieval")

    # Retrieval knobs
    bm25_candidates     = models.PositiveIntegerField(default=int(getattr(settings, "BM25_CANDIDATES", 50)))
    knn_k               = models.PositiveIntegerField(default=int(getattr(settings, "KNN_K", 80)))
    knn_num_candidates  = models.PositiveIntegerField(default=int(getattr(settings, "KNN_NUM_CANDIDATES", 256)))
    hybrid_alpha        = models.FloatField(default=float(getattr(settings, "HYBRID_ALPHA", 0.55)))  # 0=bm25 only, 1=semantic only
    rerank_top_k        = models.PositiveIntegerField(default=int(getattr(settings, "RERANK_TOP_K", 50)))
    final_top_n         = models.PositiveIntegerField(default=int(getattr(settings, "FINAL_TOP_N", 12)))
    request_timeout     = models.PositiveIntegerField(default=int(getattr(settings, "ES_REQUEST_TIMEOUT", 20)))
    rerank_model        = models.CharField(
        max_length=200,
        default=getattr(settings, "RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2"),
    )

    rerank_enabled      = models.BooleanField(
        default=bool(getattr(settings, "RERANK_ENABLED", True)),
        help_text="If off, skip cross-encoder reranking.",
    )

    # Structure / chunking
    structure_use_llm      = models.BooleanField(
        default=bool(getattr(settings, "STRUCTURE_USE_LLM", True)),
        help_text="If off, skip structuring via llm.",
    )
    structure_max_sections = models.PositiveIntegerField(default=int(getattr(settings, "STRUCTURE_MAX_SECTIONS", 500)))
    structure_windows      = models.JSONField(default=list, blank=True)  # e.g., [8000, 6000, 4000]

    is_active  = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        indexes = [models.Index(fields=["is_active", "updated_at"])]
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
        return f"{self.name} [bm25={self.bm25_candidates} knn_k={self.knn_k} alpha={self.hybrid_alpha} topN={self.final_top_n} rerank={onoff}]"

    # Cache helpers
    @staticmethod
    def _write_cache(obj: "RetrieveConfig") -> None:
        cache.set(RETRIEVE_CONFIG_CACHE_KEY, obj, timeout=CACHE_TTL)

    @staticmethod
    def _delete_cache() -> None:
        cache.delete(RETRIEVE_CONFIG_CACHE_KEY)

    def save(self, *args, **kwargs):
        if not self.structure_windows:
            default_str = str(getattr(settings, "STRUCTURE_WINDOWS", "8000,6000,4000"))
            self.structure_windows = [int(x) for x in default_str.split(",") if str(x).strip().isdigit()]

        with transaction.atomic():
            if self.is_active:
                RetrieveConfig.objects.exclude(pk=self.pk).filter(is_active=True).update(is_active=False)
            out = super().save(*args, **kwargs)
            active = (
                RetrieveConfig.objects.filter(is_active=True)
                .order_by("-updated_at")
                .first()
            )
            if active:
                RetrieveConfig._write_cache(active)
            else:
                RetrieveConfig._delete_cache()
            return out

    def delete(self, *args, **kwargs):
        out = super().delete(*args, **kwargs)
        active = (
            RetrieveConfig.objects.filter(is_active=True)
            .order_by("-updated_at")
            .first()
        )
        if active:
            RetrieveConfig._write_cache(active)
        else:
            RetrieveConfig._delete_cache()
        return out