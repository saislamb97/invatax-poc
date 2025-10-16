from __future__ import annotations

from urllib.parse import urlparse
from ipaddress import ip_address
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from user.models import ApiClient


# ==========================================================
# 🔧 Utility functions
# ==========================================================
def _normalize_hosts(entries) -> set[str]:
    """Normalize origins (URLs, domains, or IPs) to plain host/IP strings."""
    hosts = set()
    for e in entries or []:
        if not e:
            continue
        e = e.strip()
        if "://" in e:
            try:
                netloc = urlparse(e).netloc
                host = netloc.split(":")[0].lower()
                hosts.add(host)
            except Exception:
                continue
        else:
            hosts.add(e.split(":")[0].lower())
    return hosts


def _get_client_ip(request: Request) -> str | None:
    """Extract the client's IP address from headers (handles proxies)."""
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


# ==========================================================
# 🔒 Permission Class
# ==========================================================
class HasValidAPIKeyAndAllowedOrigin(BasePermission):
    """
    Allows requests only if:
      ✅ A valid API key is provided via 'Authorization: Api-Key <key>'
      ✅ AND the Origin host OR client IP is listed in ApiClient.allowed_origins
    """

    message = "Invalid API key or unauthorized origin/IP."

    def has_permission(self, request: Request, view) -> bool:
        # ------------------------------------------------------------------
        # 1️⃣ Validate API key
        # ------------------------------------------------------------------
        auth_header = request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Api-Key "):
            return False

        api_key = auth_header.split(" ", 1)[1].strip()
        try:
            client = ApiClient.objects.get(api_key=api_key, is_active=True)
        except ApiClient.DoesNotExist:
            return False

        allowed = _normalize_hosts(client.allowed_origins)

        # ------------------------------------------------------------------
        # 2️⃣ Check Origin host (preferred for browsers)
        # ------------------------------------------------------------------
        origin = request.META.get("HTTP_ORIGIN") or request.META.get("HTTP_REFERER")
        if origin:
            try:
                host = urlparse(origin).netloc.split(":")[0].lower()
                if host in allowed:
                    return True
            except Exception:
                pass

        # ------------------------------------------------------------------
        # 3️⃣ Fallback: check client IP
        # ------------------------------------------------------------------
        client_ip = _get_client_ip(request)
        if client_ip and (client_ip in allowed or (_is_ip(client_ip) and client_ip in allowed)):
            return True

        # ------------------------------------------------------------------
        # ❌ No match — deny
        # ------------------------------------------------------------------
        return False
