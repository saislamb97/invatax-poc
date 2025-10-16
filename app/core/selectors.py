# core/selectors.py
from __future__ import annotations
from typing import Optional, Type
import logging, asyncio

from django.apps import apps
from django.conf import settings
from django.db import connection, models
from django.db.utils import ProgrammingError, OperationalError
from django.core.exceptions import SynchronousOnlyOperation
from asgiref.sync import sync_to_async

from .models import LLMConfig, RetrieveConfig

log = logging.getLogger(__name__)
CACHE_TTL: int = int(getattr(settings, "CACHE_TTL", 600))

def _in_async_context() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False

def _table_exists(model: Type[models.Model]) -> bool:
    """True if the DB table for `model` exists and apps are ready.
       Never touches DB in async context (returns False quietly)."""
    if _in_async_context():
        # Don’t poke the DB from async threads
        return False
    try:
        if not apps.ready:
            return False
        tbl = model._meta.db_table
        with connection.cursor() as cursor:
            tables = connection.introspection.table_names(cursor)
        return tbl in tables
    except (SynchronousOnlyOperation, ProgrammingError, OperationalError):
        return False
    except Exception as e:  # defensive
        log.debug("[selectors] Table check failed for %s: %s", model.__name__, e)
        return False

def _safe_get_cached(model: Type[models.Model]) -> Optional[models.Model]:
    """
    Call model.get_cached() if available, guarding for app/db readiness.
    In async contexts just return None (don’t hit DB).
    """
    if _in_async_context():
        return None
    if not _table_exists(model):
        return None
    try:
        getter = getattr(model, "get_cached", None)
        if callable(getter):
            return getter()  # type: ignore[no-any-return]
        return model.objects.filter(is_active=True).order_by("-updated_at").first()
    except (SynchronousOnlyOperation, ProgrammingError, OperationalError):
        return None
    except Exception:
        log.exception("[selectors] Unexpected error while fetching cached %s", model.__name__)
        return None

def get_llm_config() -> Optional[LLMConfig]:
    """Sync: safe to call from WSGI/management/worker. Returns None in async."""
    obj = _safe_get_cached(LLMConfig)
    return obj if isinstance(obj, LLMConfig) else None

def get_retrieve_config() -> Optional[RetrieveConfig]:
    obj = _safe_get_cached(RetrieveConfig)
    return obj if isinstance(obj, RetrieveConfig) else None

# ---------- OPTIONAL: async variants when you really want DB from async ----------
async def a_get_llm_config() -> Optional[LLMConfig]:
    """Async wrapper: runs the sync getter in a thread safely."""
    return await sync_to_async(get_llm_config, thread_sensitive=True)()

async def a_get_retrieve_config() -> Optional[RetrieveConfig]:
    return await sync_to_async(get_retrieve_config, thread_sensitive=True)()
