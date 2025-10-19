# api/utils.py
from __future__ import annotations
from typing import Optional, Tuple, Set
from urllib.parse import urlparse
from ipaddress import ip_address, ip_network
from django.http import HttpRequest
from user.models import ApiClient

def get_client_ip(request: HttpRequest) -> Optional[str]:
    """
    Return the original client IP, honoring X-Forwarded-For (left-most).
    """
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")

def get_origin_host(request: HttpRequest) -> Optional[str]:
    """
    Get Origin/Referer host (no port), lowercased.
    """
    raw = request.META.get("HTTP_ORIGIN") or request.META.get("HTTP_REFERER")
    if not raw:
        return None
    try:
        return urlparse(raw).netloc.split(":")[0].lower()
    except Exception:
        return None

def extract_api_key(request: HttpRequest) -> Optional[str]:
    """
    Read 'Authorization: Api-Key <key>'.
    """
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Api-Key "):
        return None
    return auth.split(" ", 1)[1].strip()

def get_active_client(request: HttpRequest) -> Tuple[Optional[ApiClient], Optional[str]]:
    """
    Validate API key and return (client, error_message).
    """
    key = extract_api_key(request)
    if not key:
        return None, "Missing Authorization header. Use: 'Api-Key <key>'."
    try:
        client = ApiClient.objects.get(api_key=key, is_active=True)
        return client, None
    except ApiClient.DoesNotExist:
        return None, "Invalid or inactive API key."

def normalize_allowed_entries(entries) -> Set[str]:
    """
    Normalize allowed origins list into comparable tokens:
      - hostnames (example.com, .example.com)
      - http(s) URLs (converted to host)
      - exact IPs
      - CIDR blocks (e.g., 203.0.113.0/24)
      - '*' wildcard
    """
    out: Set[str] = set()
    for e in entries or []:
        if not e:
            continue
        e = e.strip()
        if e == "*":
            out.add("*")
            continue
        if "://" in e:
            try:
                host = urlparse(e).netloc.split(":")[0].lower()
                if host:
                    out.add(host)
            except Exception:
                continue
        else:
            out.add(e.split(":")[0].lower())
    return out

def host_in_allowed(host: Optional[str], allowed: Set[str]) -> bool:
    if not host:
        return False
    h = host.lower()
    if "*" in allowed:
        return True
    if h in allowed:
        return True
    # subdomain wildcard: ".example.com"
    for a in allowed:
        if a.startswith(".") and (h.endswith(a) or h == a.lstrip(".")):
            return True
    return False

def ip_in_allowed(ip: Optional[str], allowed: Set[str]) -> bool:
    if not ip:
        return False
    # exact IP match
    if ip in allowed:
        return True
    # CIDR blocks
    for a in allowed:
        if "/" in a:
            try:
                if ip_address(ip) in ip_network(a, strict=False):
                    return True
            except Exception:
                continue
    return False
