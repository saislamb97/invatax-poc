# core/selectors.py
from __future__ import annotations

from typing import Optional
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.apps import apps
from django.db.utils import ProgrammingError, OperationalError
import logging
from core.models import LLMConfig, ProjectConfig

log = logging.getLogger(__name__)

CACHE_TTL         = getattr(settings, "CACHE_TTL", 600)
LLM_CACHE_KEY     = "llm_config"
PROJECT_CACHE_KEY = "project_config"


def _table_exists(model) -> bool:
    try:
        if not apps.ready:
            return False
        tbl = model._meta.db_table
        with connection.cursor() as cursor:
            tables = connection.introspection.table_names(cursor)
        return tbl in tables
    except Exception as e:
        log.warning("[selectors] Failed table check for model %s: %s", model.__name__, str(e))
        return False


def get_llm_config() -> Optional[LLMConfig]:
    """
    Return the single *active* LLMConfig (most recently updated).
    Cached under a single global key for simplicity.
    """
    obj: Optional[LLMConfig] = cache.get(LLM_CACHE_KEY)
    if obj and getattr(obj, "is_active", False):
        return obj

    if not _table_exists(LLMConfig):
        return None

    try:
        obj = (
            LLMConfig.objects
            .filter(is_active=True)
            .order_by("-updated_at")
            .first()
        )
        if obj:
            cache.set(LLM_CACHE_KEY, obj, timeout=CACHE_TTL)
        return obj
    except (ProgrammingError, OperationalError):
        return None
    except Exception:
        return None


def get_project_config() -> Optional[ProjectConfig]:
    """
    Return the singleton ProjectConfig (cached).
    """
    obj: Optional[ProjectConfig] = cache.get(PROJECT_CACHE_KEY)
    if obj:
        return obj

    if not _table_exists(ProjectConfig):
        return None

    try:
        obj = ProjectConfig.objects.first()
        if obj:
            cache.set(PROJECT_CACHE_KEY, obj, timeout=CACHE_TTL)
        return obj
    except (ProgrammingError, OperationalError):
        return None
    except Exception:
        return None
