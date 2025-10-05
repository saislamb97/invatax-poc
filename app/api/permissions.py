# permissions.py
from __future__ import annotations

from urllib.parse import urlparse
from ipaddress import ip_address
from typing import Iterable

from rest_framework.permissions import BasePermission
from rest_framework.request import Request

from agent.selectors import get_agent


def _normalize_hosts(entries: Iterable[str]) -> set[str]:
    """Accept full URLs or bare domains/IPs; normalize to host strings."""
    hosts: set[str] = set()
    for e in entries or []:
        e = (e or "").strip()
        if not e:
            continue
        if "://" in e:
            try:
                hosts.add(urlparse(e).netloc.split(":")[0].lower())
            except Exception:
                continue
        else:
            hosts.add(e.split(":")[0].lower())
    return hosts


def _client_ip(request: Request) -> str | None:
    # Handle proxies if present
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _is_ip(value: str) -> bool:
    try:
        ip_address(value)
        return True
    except Exception:
        return False


class AllowIfOriginOrIPWhitelisted(BasePermission):
    """
    Allow any unauthenticated request IFF:
      - `bot_id` points to an active Agent, and
      - request Origin's host OR client IP is in Agent.websites (whitelist).
    """

    def has_permission(self, request: Request, view) -> bool:
        bot_id = request.query_params.get("bot_id") or request.data.get("bot_id")
        if not bot_id:
            return False

        agent = get_agent(bot_id)
        if not agent:
            return False

        allowed = _normalize_hosts(agent.websites)

        # Check Origin first (preferred for browsers)
        origin = request.META.get("HTTP_ORIGIN") or request.META.get("HTTP_REFERER")
        if origin:
            try:
                host = urlparse(origin).netloc.split(":")[0].lower()
                if host in allowed:
                    return True
            except Exception:
                pass

        # Fallback: client IP
        cip = _client_ip(request)
        if cip and ((cip in allowed) or (_is_ip(cip) and cip in allowed)):
            return True

        return False
