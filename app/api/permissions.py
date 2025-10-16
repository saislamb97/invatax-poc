# api/permissions.py
from __future__ import annotations
import logging
from urllib.parse import urlparse
from ipaddress import ip_address
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from user.models import ApiClient

log = logging.getLogger("permissions.api.permissions")

def _normalize_hosts(entries) -> set[str]:
    hosts = set()
    for e in entries or []:
        if not e:
            continue
        e = e.strip()
        if e == "*":
            hosts.add("*")
            continue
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

def _host_in_allowed(host: str | None, allowed: set[str]) -> bool:
    if not host:
        return False
    host = host.lower()
    if "*" in allowed:
        return True
    if host in allowed:
        return True
    # accept entries like ".tm8.ai" for any subdomain
    for a in allowed:
        if a.startswith(".") and (host.endswith(a) or host == a.lstrip(".")):
            return True
    return False

def _get_client_ip(request: Request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        # left-most is the original client; trim spaces
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")

def _is_ip(value: str) -> bool:
    try:
        ip_address(value)
        return True
    except Exception:
        return False

def _redact_api_key(raw: str) -> str:
    try:
        if raw.startswith("Api-Key "):
            val = raw.split(" ", 1)[1].strip()
            return f"Api-Key ****{val[-4:]}"
        return raw
    except Exception:
        return raw

class HasValidAPIKeyAndAllowedOrigin(BasePermission):
    """
    Requires:
      - Authorization: Api-Key <key>
      - AND one of:
          * Origin/Referer host in allowed_origins, OR
          * Host header in allowed_origins (for server-to-server / curl), OR
          * Client IP in allowed_origins
    """
    message = "Invalid API key or unauthorized origin/IP."

    def has_permission(self, request: Request, view) -> bool:
        origin = request.META.get("HTTP_ORIGIN")
        referer = request.META.get("HTTP_REFERER")
        host_hdr = request.get_host().split(":")[0] if request.get_host() else None
        ip = _get_client_ip(request)
        auth_header = request.headers.get("Authorization", "")

        log.info(
            "[auth] method=%s path=%s origin=%s referer=%s host=%s ip=%s auth=%s",
            request.method, request.path, origin, referer, host_hdr, ip, _redact_api_key(auth_header)
        )

        if not auth_header.startswith("Api-Key "):
            self.message = "Missing Authorization header. Use: 'Api-Key <key>'."
            log.warning("[auth] missing_or_bad_scheme ip=%s path=%s raw_auth_header=%r", ip, request.path, auth_header)
            return False

        api_key = auth_header.split(" ", 1)[1].strip()
        try:
            client = ApiClient.objects.get(api_key=api_key, is_active=True)
        except ApiClient.DoesNotExist:
            self.message = "Invalid or inactive API key."
            log.warning("[auth] bad_api_key ip=%s path=%s tail=%s", ip, request.path, api_key[-4:])
            return False

        allowed = _normalize_hosts(client.allowed_origins)

        # 1) Origin/Referer check (browser calls)
        check = origin or referer
        if check:
            try:
                origin_host = urlparse(check).netloc.split(":")[0].lower()
            except Exception:
                origin_host = None
            if _host_in_allowed(origin_host, allowed):
                log.info("[auth] origin_ok host=%s", origin_host)
                return True

        # 2) Host header check (curl/server-to-server)
        if _host_in_allowed(host_hdr, allowed):
            log.info("[auth] host_ok host=%s", host_hdr)
            return True

        # 3) Client IP fallback
        if ip and (ip in allowed or (_is_ip(ip) and ip in allowed)):
            log.info("[auth] ip_ok ip=%s", ip)
            return True

        self.message = "Origin/Host/IP not allowed for this API key."
        log.warning("[auth] origin_host_ip_denied ip=%s host=%s allowed=%s", ip, host_hdr, sorted(allowed))
        return False
