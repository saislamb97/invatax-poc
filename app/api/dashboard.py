# dashboard.py
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Count
from django.db.models.functions import ExtractHour, TruncDate
from django.utils import timezone

from agent.models import Agent
from agent.selectors import get_agents_by_user
from memory.models import Chat
from billing.models import Subscription  # ✅ corrected import


CACHE_TTL_SECONDS = 60  # small, safe cache to smooth bursts


def get_dashboard_data(user_id: int, start: datetime, end: datetime) -> Dict[str, Any]:
    """
    Private dashboard aggregates between [start, end].
    Models: Agent (+Avatar), Chat, Subscription, and user basics.
    """
    # Normalize window
    tz = timezone.get_current_timezone()
    if timezone.is_naive(start):
        start = timezone.make_aware(start, tz)
    if timezone.is_naive(end):
        end = timezone.make_aware(end, tz)

    # small cache to avoid recomputing on rapid reloads
    ckey = f"dash:v2:u:{user_id}:s:{start.isoformat()}:e:{end.isoformat()}"
    cached = cache.get(ckey)
    if cached:
        return cached

    # Agents (cached via selector; already select_related("avatar","voice"))
    agents = list(get_agents_by_user(user_id))
    payload = _empty_dashboard()
    payload["user"] = user_info(user_id)

    if not agents:
        cache.set(ckey, payload, CACHE_TTL_SECONDS)
        return payload

    agent_ids = [a.id for a in agents]
    agents_by_id = {a.id: a for a in agents}

    # Windowed chats
    chats_qs = (
        Chat.objects
        .filter(agent_id__in=agent_ids, created_at__gte=start, created_at__lte=end)
        .only("id", "agent_id", "visitor_id", "query", "answer", "created_at")
    )

    # All-time chats (some overview metrics)
    all_time_chats_qs = Chat.objects.filter(agent_id__in=agent_ids).only("id", "agent_id")

    payload.update({
        "dashboard_metrics": dashboard_metrics(agents, chats_qs, all_time_chats_qs),
        "avatar_usage_metrics": avatar_usage_metrics(agents, all_time_chats_qs),
        "hour_zone_metrics": hour_zone_metrics(chats_qs),
        "activity_timeseries": activity_timeseries(chats_qs),
        "agents_summary": agents_summary(chats_qs, agents_by_id),
        "subscription_summary": subscription_summary(user_id),
    })

    cache.set(ckey, payload, CACHE_TTL_SECONDS)
    return payload


# --------------------------- User info ---------------------------

def user_info(user_id: int) -> Dict[str, Any]:
    User = get_user_model()
    try:
        u = (
            User.objects
            .only("id", "email", "username", "first_name", "last_name", "country", "profile")
            .get(pk=user_id)
        )
    except User.DoesNotExist:
        return {"id": user_id, "email": None, "username": None, "first_name": None,
                "last_name": None, "country": None, "profile": None}

    return {
        "id": u.id,
        "email": u.email,
        "username": u.username,
        "first_name": u.first_name,
        "last_name": u.last_name,
        "country": getattr(u, "country", None),
        "profile": u.profile.url if getattr(u, "profile", None) else None,
    }


# --------------------------- Sections ---------------------------

def dashboard_metrics(
    agents: List[Agent],
    chats_qs,
    all_time_chats_qs,
) -> Dict[str, Any]:
    total_agents = len(agents)

    # last 5 created
    last_5 = sorted(agents, key=lambda a: a.created_at, reverse=True)[:5]
    last_5_created = [
        {
            "bot_id": str(a.bot_id),
            "name": a.name,
            "created_at": a.created_at.isoformat(),
            "thumbnail": a.avatar.thumbnail.url if (a.avatar and a.avatar.thumbnail) else None,
        }
        for a in last_5
    ]

    # Active vs inactive in window
    active_counts = chats_qs.values("agent_id").annotate(total_chats=Count("id"))
    active_agent_ids = {row["agent_id"] for row in active_counts if row["total_chats"] > 0}
    active_count = len(active_agent_ids)
    active_pct = round(active_count / total_agents * 100) if total_agents else 0

    active_agents, inactive_agents = [], []
    for a in agents:
        item = {
            "bot_id": str(a.bot_id),
            "name": a.name,
            "thumbnail": a.avatar.thumbnail.url if (a.avatar and a.avatar.thumbnail) else None,
        }
        (active_agents if a.id in active_agent_ids else inactive_agents).append(item)

    # All-time total chats
    total_chats_all_time = all_time_chats_qs.count()

    # Top 5 recently chatted agents (first occurrence by most recent message)
    top5, seen = [], set()
    for ch in chats_qs.order_by("-created_at"):
        aid = ch.agent_id
        if aid in seen:
            continue
        seen.add(aid)
        a = next((x for x in agents if x.id == aid), None)
        if a:
            top5.append({
                "bot_id": str(a.bot_id),
                "name": a.name,
                "thumbnail": a.avatar.thumbnail.url if (a.avatar and a.avatar.thumbnail) else None,
                "last_chat_time": ch.created_at.isoformat(),
            })
        if len(top5) == 5:
            break

    return {
        "total_agents": total_agents,
        "last_5_created_agents": last_5_created,
        "active_agents": active_agents,
        "inactive_agents": inactive_agents,
        "active_agents_percentage": active_pct,
        "inactive_agents_percentage": (100 - active_pct) if total_agents else 0,
        "total_chats_all_time": total_chats_all_time,
        "top_5_last_agents_chatted": top5,
    }


def avatar_usage_metrics(agents: List[Agent], all_time_chats_qs) -> Dict[str, Any]:
    from collections import defaultdict
    category_counts = defaultdict(int)
    category_chats = defaultdict(int)
    category_agents = defaultdict(list)
    gender_counts = defaultdict(int)
    gender_chats = defaultdict(int)

    per_agent_counts = dict(
        all_time_chats_qs.values("agent_id").annotate(c=Count("id")).values_list("agent_id", "c")
    )

    for a in agents:
        cat = (a.avatar.category if a.avatar else None) or "business"
        gen = (a.avatar.gender if a.avatar else None) or "male"

        category_counts[cat] += 1
        gender_counts[gen] += 1

        c = int(per_agent_counts.get(a.id, 0))
        category_chats[cat] += c
        gender_chats[gen] += c

        category_agents[cat].append({
            "bot_id": str(a.bot_id),
            "name": a.name,
            "thumbnail": a.avatar.thumbnail.url if (a.avatar and a.avatar.thumbnail) else None,
        })

    total_with_avatar = sum(1 for a in agents if a.avatar_id)

    category = [{
        "category": cat,
        "count": cnt,
        "percentage": round((cnt / total_with_avatar * 100)) if total_with_avatar else 0,
        "total_chats": int(category_chats.get(cat, 0)),
        "agents": category_agents.get(cat, []),
    } for cat, cnt in category_counts.items()]

    gender = [{
        "gender": g,
        "count": cnt,
        "percentage": round((cnt / total_with_avatar * 100)) if total_with_avatar else 0,
        "total_chats": int(gender_chats.get(g, 0)),
    } for g, cnt in gender_counts.items()]

    return {"category": category, "gender": gender}


def hour_zone_metrics(chats_qs) -> Dict[str, Any]:
    """
    8 × 3-hour buckets; counts + unique visitors.
    """
    from django.db.models import Case, When, IntegerField, Value

    qs = chats_qs.annotate(hour=ExtractHour("created_at")).annotate(
        zone=Case(
            When(hour__lt=3, then=Value(0)),
            When(hour__lt=6, then=Value(1)),
            When(hour__lt=9, then=Value(2)),
            When(hour__lt=12, then=Value(3)),
            When(hour__lt=15, then=Value(4)),
            When(hour__lt=18, then=Value(5)),
            When(hour__lt=21, then=Value(6)),
            default=Value(7),
            output_field=IntegerField(),
        )
    )
    agg = qs.values("zone").annotate(
        total_chats=Count("id"),
        unique_visitors=Count("visitor_id", distinct=True),
    )

    zones = {i: {"total_chats": 0, "unique_visitors": 0} for i in range(8)}
    for row in agg:
        zones[row["zone"]] = {"total_chats": row["total_chats"], "unique_visitors": row["unique_visitors"]}

    out = []
    for z in range(8):
        start_h, end_h = z * 3, z * 3 + 2
        out.append({
            "zone": z,
            "hour_range": f"{start_h:02d}:00 - {end_h:02d}:59",
            **zones[z],
        })

    peak_visitors = max(out, key=lambda x: x["unique_visitors"], default={})
    peak_chats = max(out, key=lambda x: x["total_chats"], default={})
    return {"zones": out, "peak_visitors_zone": peak_visitors, "peak_chats_zone": peak_chats}


def activity_timeseries(chats_qs) -> List[Dict[str, Any]]:
    """
    Daily series over the window:
      [{ "date": "YYYY-MM-DD", "total_chats": N, "unique_visitors": M }]
    """
    rows = (
        chats_qs
        .annotate(d=TruncDate("created_at"))
        .values("d")
        .annotate(total_chats=Count("id"), unique_visitors=Count("visitor_id", distinct=True))
        .order_by("d")
    )
    return [{"date": r["d"].isoformat(), "total_chats": r["total_chats"], "unique_visitors": r["unique_visitors"]}
            for r in rows]


def agents_summary(chats_qs, agents_by_id: Dict[int, Agent]) -> List[Dict[str, Any]]:
    """
    Per-agent stats within the window: chats, unique visitors, last_chat_at.
    """
    # counts
    counts = dict(chats_qs.values("agent_id").annotate(c=Count("id")).values_list("agent_id", "c"))
    visitors = dict(
        chats_qs.values("agent_id").annotate(v=Count("visitor_id", distinct=True)).values_list("agent_id", "v")
    )
    # last chat per agent (walk once over ordered qs)
    last_seen: Dict[int, datetime] = {}
    for ch in chats_qs.order_by("-created_at").only("agent_id", "created_at"):
        if ch.agent_id not in last_seen:
            last_seen[ch.agent_id] = ch.created_at

    out: List[Dict[str, Any]] = []
    for aid, a in agents_by_id.items():
        out.append({
            "bot_id": str(a.bot_id),
            "name": a.name,
            "avatar": a.avatar.thumbnail.url if (a.avatar and a.avatar.thumbnail) else None,
            "total_chats": int(counts.get(aid, 0)),
            "unique_visitors": int(visitors.get(aid, 0)),
            "last_chat_at": last_seen.get(aid).isoformat() if aid in last_seen else None,
        })
    return sorted(out, key=lambda x: x["total_chats"], reverse=True)


def subscription_summary(user_id: int) -> Dict[str, Any]:
    sub = (
        Subscription.objects
        .filter(user_id=user_id)
        .select_related("package")
        .order_by("-created_at")
        .first()
    )
    if not sub:
        return {
            "has_subscription": False,
            "status": "NONE",
            "plan": None,
            "billing_cycle": None,
            "is_current": False,
            "days_remaining": 0,
            "period_start": None,
            "period_end": None,
            "price_locked": "0.00",
        }
    return {
        "has_subscription": True,
        "status": sub.status,
        "plan": sub.package.name if sub.package_id else None,
        "billing_cycle": sub.billing_cycle,
        "is_current": sub.is_current,
        "days_remaining": sub.days_remaining,
        "period_start": sub.current_period_start.isoformat() if sub.current_period_start else None,
        "period_end": sub.current_period_end.isoformat() if sub.current_period_end else None,
        "price_locked": str(sub.price_locked),
    }


def _empty_dashboard() -> Dict[str, Any]:
    return {
        "user": {"id": None, "email": None, "username": None, "first_name": None,
                 "last_name": None, "country": None, "profile": None},
        "dashboard_metrics": {
            "total_agents": 0,
            "last_5_created_agents": [],
            "active_agents": [],
            "inactive_agents": [],
            "active_agents_percentage": 0,
            "inactive_agents_percentage": 0,
            "total_chats_all_time": 0,
            "top_5_last_agents_chatted": [],
        },
        "avatar_usage_metrics": {"category": [], "gender": []},
        "hour_zone_metrics": {"zones": [], "peak_visitors_zone": {}, "peak_chats_zone": {}},
        "activity_timeseries": [],
        "agents_summary": [],
        "subscription_summary": {
            "has_subscription": False, "status": "NONE", "plan": None, "billing_cycle": None,
            "is_current": False, "days_remaining": 0, "period_start": None, "period_end": None,
            "price_locked": "0.00",
        },
    }
