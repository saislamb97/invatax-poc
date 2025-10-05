# dashboard.py
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Dict, Any, Iterable

from django.db.models import Count, QuerySet
from django.utils import timezone

from agent.models import Agent
from memory.models import Chat


def agent_dashboard_metrics(user_agents) -> Dict[str, Any]:
    """High-level KPIs: agents count, chats count, visitors count, voice/text split."""
    if isinstance(user_agents, QuerySet):
        agent_ids = list(user_agents.values_list("id", flat=True))
        total_agents = user_agents.count()
    else:
        agents_list = list(user_agents)
        agent_ids = [a.id for a in agents_list]
        total_agents = len(agents_list)

    chat_qs = Chat.objects.filter(agent_id__in=agent_ids)

    total_chats = chat_qs.count()
    total_unique_visitors = chat_qs.values("visitor_id").distinct().count()

    try:
        total_voice = chat_qs.filter(is_voice=True).count()
    except Exception:
        total_voice = 0

    voice_pct = round(total_voice / total_chats * 100) if total_chats else 0
    text_pct = 100 - voice_pct if total_chats else 0

    return {
        "total_agents": total_agents,
        "total_chats": total_chats,
        "total_visitors": total_unique_visitors,
        "voice_percentage": voice_pct,
        "text_percentage": text_pct,
    }


def agent_engagement_chart(start_date, end_date, user, user_agents) -> Dict[str, Any]:
    """Timeseries by day → per agent: unique visitors, total queries, avatar."""
    meta = {}
    for a in user_agents:
        thumb = a.avatar.thumbnail.url if getattr(a, "avatar", None) and getattr(a.avatar, "thumbnail", None) else ""
        meta[a.id] = {"name": a.name, "avatar": thumb}

    chats = (
        Chat.objects
        .filter(agent_id__in=meta.keys(), created_at__gte=start_date, created_at__lte=end_date)
        .only("agent_id", "visitor_id", "created_at")
        .order_by("-created_at")
    )

    out = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: {
        "unique_visitors": set(),
        "total_queries": 0,
        "avatar": ""
    })))

    for ch in chats:
        day = ch.created_at.strftime("%A")
        date_str = ch.created_at.strftime("%Y-%m-%d")
        a = meta.get(ch.agent_id)
        if not a:
            continue
        name = a["name"]
        out[day][date_str][name]["unique_visitors"].add(ch.visitor_id)
        out[day][date_str][name]["total_queries"] += 1
        out[day][date_str][name]["avatar"] = a["avatar"]

    result = {}
    for day, by_date in out.items():
        for d, by_agent in by_date.items():
            key = f"{day}-{d.replace('-', '.')}"
            result[key] = {
                k: {
                    "unique_visitors": len(v["unique_visitors"]),
                    "total_queries": v["total_queries"],
                    "avatar": v["avatar"],
                }
                for k, v in by_agent.items()
            }

    ordered_keys = sorted(result, key=lambda k: datetime.strptime(k.split("-")[1], "%Y.%m.%d"))
    return {k: result[k] for k in ordered_keys}


def agent_frequent_questions(user_agents, agent_id: int | None = None) -> list[str]:
    """Top 10 most common queries for given agent(s)."""
    if agent_id:
        qs = Chat.objects.filter(agent_id=agent_id)
    else:
        try:
            agent_ids = list(user_agents.values_list("id", flat=True))
        except Exception:
            agent_ids = [a.id for a in user_agents]
        qs = Chat.objects.filter(agent_id__in=agent_ids)

    rows = (
        qs.values("query")
        .exclude(query__isnull=True)
        .exclude(query__exact="")
        .annotate(freq=Count("query"))
        .order_by("-freq")[:10]
    )
    return [r["query"] for r in rows]
