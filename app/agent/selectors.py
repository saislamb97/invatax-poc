# agent/selectors.py
from __future__ import annotations
from typing import Optional, List
from django.core.cache import cache
from django.conf import settings
from django.db.models import QuerySet
from .models import Agent

CACHE_TTL = getattr(settings, "CACHE_TTL", 600)

def get_agent(bot_id: str | None = None, agent_id: int | None = None) -> Optional[Agent]:
    if not bot_id and not agent_id:
        return None

    key = f"agent:{bot_id or agent_id}"
    obj = cache.get(key)
    if obj:
        return obj if obj.is_active else None

    qs = Agent.objects.select_related("avatar", "voice", "user", "appearance")
    try:
        obj = qs.get(bot_id=bot_id, is_active=True) if bot_id else qs.get(id=agent_id, is_active=True)
        cache.set(f"agent:{obj.bot_id}", obj, timeout=CACHE_TTL)
        cache.set(f"agent:{obj.pk}", obj, timeout=CACHE_TTL)
        return obj
    except Agent.DoesNotExist:
        return None


def get_agents_by_user(user_id: int) -> List[Agent]:
    key = f"agent_list:user:{user_id}"
    lst = cache.get(key)
    if lst is not None:
        return [a for a in lst if a.is_active]

    qs: QuerySet[Agent] = Agent.objects.filter(user_id=user_id, is_active=True).select_related(
        "avatar", "voice", "appearance"
    )
    lst = list(qs)
    cache.set(key, lst, timeout=CACHE_TTL)
    return lst
