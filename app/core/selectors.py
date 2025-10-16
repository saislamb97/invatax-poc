# core/selectors.py
from __future__ import annotations

from typing import Optional, Type
import logging

from django.apps import apps
from django.conf import settings
from django.core.cache import cache  # not used directly here, but fine to keep if you log/debug
from django.db import connection, models
from django.db.utils import ProgrammingError, OperationalError

from .models import LLMConfig, RetrieveConfig

log = logging.getLogger(__name__)

CACHE_TTL: int = int(getattr(settings, "CACHE_TTL", 600))  # left for potential callers


def _table_exists(model: Type[models.Model]) -> bool:
    """True if the DB table for `model` exists and apps are ready."""
    try:
        if not apps.ready:
            return False
        tbl = model._meta.db_table
        with connection.cursor() as cursor:
            tables = connection.introspection.table_names(cursor)
        return tbl in tables
    except Exception as e:  # pragma: no cover (defensive)
        log.warning("[selectors] Table check failed for %s: %s", model.__name__, e)
        return False


def _safe_get_cached(model: Type[models.Model]) -> Optional[models.Model]:
    """
    Call model.get_cached() if available, guarding for app/db readiness and migration-time errors.
    Falls back to a direct active-row lookup if the model lacks get_cached().
    """
    if not _table_exists(model):
        return None

    try:
        getter = getattr(model, "get_cached", None)
        if callable(getter):
            return getter()  # type: ignore[no-any-return]
        # Fallback for non-mixin models (kept for compatibility)
        return (
            model.objects.filter(is_active=True)
            .order_by("-updated_at")
            .first()
        )
    except (ProgrammingError, OperationalError):
        return None
    except Exception:
        log.exception("[selectors] Unexpected error while fetching cached %s", model.__name__)
        return None


def get_llm_config() -> Optional[LLMConfig]:
    """Return the active LLMConfig (cached in the model mixin)."""
    obj = _safe_get_cached(LLMConfig)
    return obj if isinstance(obj, LLMConfig) else None


def get_retrieve_config() -> Optional[RetrieveConfig]:
    """Return the active RetrieveConfig (cached in the model mixin)."""
    obj = _safe_get_cached(RetrieveConfig)
    return obj if isinstance(obj, RetrieveConfig) else None
