# mcp/tools/analysis.py
from __future__ import annotations
import logging
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.utils import timezone
from langchain_core.tools import tool
from elasticsearch_dsl.connections import connections
from agent.models import Agent

log = logging.getLogger(__name__)

IDX_CHAT = getattr(settings, "ES_INDEX_CHAT", "chat_history")
ES_REQUEST_TIMEOUT = int(getattr(settings, "ES_REQUEST_TIMEOUT", 20))

# ------------------ ES helpers ------------------
def _es():
    try:
        return connections.get_connection("default")
    except Exception:
        cfg = getattr(settings, "ELASTICSEARCH_DSL", None)
        if isinstance(cfg, dict) and "default" in cfg:
            connections.configure(**cfg)
            return connections.get_connection("default")
        raise RuntimeError("Elasticsearch 'default' connection is not configured.")

def _since(days: Optional[int]):
    if not days or days <= 0:
        return None
    return timezone.now() - timedelta(days=days)

def _tenant_filter(user_id: int) -> Dict[str, Any]:
    return {"term": {"tenant.user_id": user_id}}

def _bot_filter(bot_ids: List[str]) -> Dict[str, Any]:
    if not bot_ids:
        return {"match_all": {}}
    return {"terms": {"bot_id": [str(b) for b in bot_ids]}}

def _time_filter(since_dt) -> Dict[str, Any]:
    if not since_dt:
        return {"match_all": {}}
    return {"range": {"created_at": {"gte": since_dt.isoformat()}}}

def _id2name(bot_ids: List[str], user_id: int) -> Dict[str, str]:
    if not Agent or not bot_ids:
        return {}
    qs = Agent.objects.filter(
        user_id=user_id, bot_id__in=bot_ids, is_active=True
    ).values("bot_id", "name")
    return {str(r["bot_id"]): r["name"] for r in qs}

# ------------------ Tools ------------------
@tool
def analytic_counts(
    user_id: int,
    agent_bot_ids: List[str],
    days: Optional[int] = None,
    include_agent_names: bool = False,
) -> Dict[str, Any]:
    """
    Summarize **chat activity volume** for a tenant, optionally scoped to specific bots and/or a time window.

    Use this when you need high-level KPIs like total chats, unique visitors, and a per-agent breakdown.

    Args:
        user_id (int): Tenant/user id used for multi-tenant isolation. **Required.**
        agent_bot_ids (List[str]): Restrict to these bot IDs. Empty list = include all bots for the tenant.
        days (Optional[int]): Limit to last N days (e.g., 7, 30). If `None` or <= 0, uses all available time.
        include_agent_names (bool): If true, enriches each per-agent row with the Agent name from the DB.

    Returns:
        Dict[str, Any]: Object with:
            - **user_id** (int): Echo of input.
            - **days** (Optional[int]): Echo of input (or None).
            - **total_chats** (int): Total number of chat messages in the window.
            - **visitors** (int): Approx. unique visitors (ES cardinality of `visitor`).
            - **per_agent** (List[Dict]): List like:
                  { "bot_id": "uuid", "chats": 123, "name": "Support Bot?" (optional) }

    Behavior & Guarantees:
        - Always returns the above keys; on failure returns {"error": "query_failed"}.
        - Time window is applied using the `created_at` field.
        - If `agent_bot_ids` is empty, all bots for the tenant are included.

    Examples:
        >>> analytic_counts(user_id=42, agent_bot_ids=[], days=30, include_agent_names=True)
        >>> analytic_counts(user_id=42, agent_bot_ids=["b1","b2"], days=None)

    Edge Cases:
        - No data → counts are 0 with empty `per_agent`.
        - Large bot sets → aggregation is still bounded via ES `size` (500).
    """
    es = _es()
    since_dt = _since(days)
    try:
        res = es.search(
            index=IDX_CHAT,
            body={
                "size": 0,
                "query": {
                    "bool": {
                        "filter": [
                            _tenant_filter(user_id),
                            _bot_filter(agent_bot_ids),
                            _time_filter(since_dt),
                        ]
                    }
                },
                "aggs": {
                    "visitors": {"cardinality": {"field": "visitor_id"}},
                    "per_bot": {"terms": {"field": "bot_id", "size": 500}},
                },
            },
            request_timeout=ES_REQUEST_TIMEOUT,
        )
        total = int(res.get("hits", {}).get("total", {}).get("value", 0))
        visitors = int(res.get("aggregations", {}).get("visitors", {}).get("value", 0))
        per_bot_buckets = res.get("aggregations", {}).get("per_bot", {}).get("buckets", [])
        per_bot = [{"bot_id": b["key"], "chats": int(b["doc_count"])} for b in per_bot_buckets]

        if include_agent_names and per_bot:
            names = _id2name([p["bot_id"] for p in per_bot], user_id)
            for p in per_bot:
                p["name"] = names.get(p["bot_id"])

        return {
            "user_id": user_id,
            "days": days,
            "total_chats": total,
            "visitors": visitors,
            "per_agent": per_bot,
        }
    except Exception:
        log.exception("[analysis] analytic_counts failed")
        return {"error": "query_failed"}


@tool
def analytic_messages_per_day(
    user_id: int,
    agent_bot_ids: List[str],
    days: int = 30,
    include_agent_names: bool = False,
) -> Dict[str, Any]:
    """
    Produce a **daily message count time-series** per bot for the last N days.

    Use this to plot activity trends (e.g., sparkline/line charts) or compare bot traffic over time.

    Args:
        user_id (int): Tenant/user id for filtering. **Required.**
        agent_bot_ids (List[str]): Restrict to these bot IDs. Empty list = include all tenant bots.
        days (int): Number of days **back from now** to include (default: 30).
        include_agent_names (bool): If true, add the Agent `name` for each series if available.

    Returns:
        Dict[str, Any] with:
            - **days** (int): Echo of input window length.
            - **series** (List[Dict]): One item per bot:
                {
                  "bot_id": "uuid",
                  "name": "Support Bot" (optional),
                  "points": [ {"day": "YYYY-MM-DD", "value": <int>}, ... ]
                }

    Behavior & Guarantees:
        - Returns {"error": "query_failed", "series": []} on failure.
        - Histogram is built with ES `date_histogram` (calendar interval = "day").
        - Days with zero events may be omitted by ES; consumer may need to reindex/zero-fill.

    Examples:
        >>> analytic_messages_per_day(42, ["b1","b2"], days=14, include_agent_names=True)
        >>> analytic_messages_per_day(42, [], days=7)

    Edge Cases:
        - If `days` <= 0, a sane fallback still constrains to ~`days` using now - `days`.
        - Very sparse data → short or empty `points` arrays.
    """
    es = _es()
    since_dt = _since(days) or (timezone.now() - timedelta(days=days))
    try:
        res = es.search(
            index=IDX_CHAT,
            body={
                "size": 0,
                "query": {
                    "bool": {
                        "filter": [
                            _tenant_filter(user_id),
                            _bot_filter(agent_bot_ids),
                            _time_filter(since_dt),
                        ]
                    }
                },
                "aggs": {
                    "per_bot": {
                        "terms": {"field": "bot_id", "size": 500},
                        "aggs": {
                            "per_day": {
                                "date_histogram": {
                                    "field": "created_at",
                                    "calendar_interval": "day",
                                    "format": "yyyy-MM-dd",
                                }
                            }
                        },
                    }
                },
            },
            request_timeout=ES_REQUEST_TIMEOUT,
        )
        name_map = _id2name(agent_bot_ids, user_id) if include_agent_names else {}
        series: List[Dict[str, Any]] = []
        for b in res.get("aggregations", {}).get("per_bot", {}).get("buckets", []):
            key = b["key"]
            pts = [
                {"day": p.get("key_as_string") or p.get("key"), "value": int(p.get("doc_count", 0))}
                for p in b.get("per_day", {}).get("buckets", [])
            ]
            series.append({"bot_id": key, "name": name_map.get(key), "points": pts})
        return {"days": days, "series": series}
    except Exception:
        log.exception("[analysis] analytic_messages_per_day failed")
        return {"error": "query_failed", "series": []}


@tool
def analytic_top_question_kinds(
    user_id: int,
    agent_bot_ids: List[str],
    days: Optional[int] = None,
    top_k: int = 8,
) -> Dict[str, Any]:
    """
    Classify and count the **most common user question categories** over a recent sample.

    Great for producing bar charts or a compact “What are users asking?” snapshot.

    Heuristic Categories (substring rules, order-matched):
      - **billing**: invoice, refund, charge, receipt, payment
      - **pricing**: price, plan, cost, subscription, upgrade
      - **tech**: error, api, integrat*, deploy, latency, timeout, server, auth, token
      - **onboarding**: start, setup, install, "how do i", getting started, tutorial
      - **account**: login, password, account, profile, email change
      - **bug**: bug, issue, broken, “doesn't work”, “not working”, crash
      - **smalltalk**: hello/hi/hey, thanks/thank you, bye, good morning/evening
      - **other**: fallback if nothing matches

    Args:
        user_id (int): Tenant/user id. **Required.**
        agent_bot_ids (List[str]): Restrict to these bots; empty = all bots.
        days (Optional[int]): If set, only sample questions from the last N days; else all time.
        top_k (int): Number of top categories to return (default: 8). Minimum returned will be 1 if any data exists.

    Returns:
        Dict[str, Any]:
            - **days** (Optional[int]): Echo of input.
            - **kinds** (List[Dict]): Top categories:
                [{ "label": "tech", "count": 123 }, { "label": "pricing", "count": 45 }, ...]

    Behavior & Guarantees:
        - Samples up to ~2000 most recent questions (sorted DESC by `created_at`).
        - Returns {"error": "query_failed"} on failure.
        - Very small datasets may still return categories with small counts.

    Examples:
        >>> analytic_top_question_kinds(42, [], days=30, top_k=5)
        >>> analytic_top_question_kinds(42, ["b1"], days=None)

    Notes & Limitations:
        - This is a **heuristic** classifier based on simple substrings; it is language- and domain-dependent.
        - Consider downstream re-labeling or grouping if needed.
    """
    es = _es()
    since_dt = _since(days)
    limit = 2000
    try:
        res = es.search(
            index=IDX_CHAT,
            body={
                "query": {
                    "bool": {
                        "filter": [
                            _tenant_filter(user_id),
                            _bot_filter(agent_bot_ids),
                            _time_filter(since_dt),
                        ]
                    }
                },
                "sort": [{"created_at": {"order": "desc"}}],
                "_source": ["query"],
                "size": limit,
            },
            request_timeout=ES_REQUEST_TIMEOUT,
        )
        rows = [h.get("_source", {}).get("query", "") for h in res.get("hits", {}).get("hits", [])]
    except Exception:
        log.exception("[analysis] analytic_top_question_kinds failed")
        return {"error": "query_failed"}

    from collections import Counter
    buckets = Counter()
    rules = [
        ("billing",    ["invoice", "billing", "refund", "charge", "receipt", "payment"]),
        ("pricing",    ["price", "plan", "cost", "subscription", "upgrade", "downgrade"]),
        ("tech",       ["error", "api", "integrat", "deploy", "latency", "timeout", "server", "auth", "token"]),
        ("onboarding", ["start", "setup", "install", "how do i", "getting started", "tutorial"]),
        ("account",    ["login", "password", "account", "profile", "email change"]),
        ("bug",        ["bug", "issue", "broken", "doesn't work", "not working", "crash"]),
        ("smalltalk",  ["hello", "hi ", "hey ", "thanks", "thank you", "bye", "good morning", "good evening"]),
    ]
    def classify(q: str) -> str:
        ql = (q or "").lower()
        for label, keys in rules:
            if any(k in ql for k in keys):
                return label
        return "other"

    for q in rows:
        buckets[classify(q)] += 1

    top = buckets.most_common(max(1, top_k))
    return {"days": days, "kinds": [{"label": k, "count": v} for k, v in top]}

# Canonical registry (mirror engine naming)
ANALYSIS_TOOLS: Dict[str, Any] = {
    "analytic_counts": analytic_counts,
    "analytic_messages_per_day": analytic_messages_per_day,
    "analytic_top_question_kinds": analytic_top_question_kinds,
}
