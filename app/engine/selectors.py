from __future__ import annotations

import logging
from typing import Optional

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.apps import apps
from django.db.utils import ProgrammingError, OperationalError

from engine.models import RetrieveConfig

log = logging.getLogger(__name__)

CACHE_TTL                 = getattr(settings, "CACHE_TTL", 600)
RETRIEVE_CONFIG_CACHE_KEY = "retrieve_config"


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

def get_retrieve_config() -> Optional[RetrieveConfig]:
    # Cache first
    obj: Optional[RetrieveConfig] = cache.get(RETRIEVE_CONFIG_CACHE_KEY)
    if obj and getattr(obj, "is_active", False):
        log.info("[selectors] Loaded RetrieveConfig from cache: id=%s", obj.id)
        return obj
    else:
        log.info("[selectors] No active RetrieveConfig in cache.")

    # Don’t touch DB if table isn’t there yet
    if not _table_exists(RetrieveConfig):
        log.warning("[selectors] Skipping DB fetch: RetrieveConfig table does not exist.")
        return None

    # Safe ORM access
    try:
        obj = (
            RetrieveConfig.objects
            .filter(is_active=True)
            .order_by("-updated_at")
            .first()
        )
        if obj:
            log.info("[selectors] Loaded RetrieveConfig from DB: id=%s", obj.id)
            cache.set(RETRIEVE_CONFIG_CACHE_KEY, obj, timeout=CACHE_TTL)
        else:
            log.info("[selectors] No active RetrieveConfig found in DB.")
        return obj
    except (ProgrammingError, OperationalError) as db_err:
        log.error("[selectors] DB error while fetching RetrieveConfig: %s", str(db_err))
        return None
    except Exception as e:
        log.exception("[selectors] Unexpected error in get_retrieve_config")
        return None
