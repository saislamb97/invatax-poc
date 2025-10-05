# billing/decorators.py
from __future__ import annotations

import functools
import logging
from typing import Callable, Iterable, Optional, Literal, Any, Dict

from django.contrib import messages
from django.http import (
    HttpRequest, HttpResponse, HttpResponseForbidden, JsonResponse, HttpResponseRedirect
)
from django.shortcuts import redirect
from django.utils.timezone import now, timedelta

from billing.models import Package, Subscription
from billing.selectors import (
    get_current_subscription,
)

logger = logging.getLogger(__name__)


# ===========================
# Helpers
# ===========================

def _wants_json(request: HttpRequest) -> bool:
    """
    Heuristic to decide if we should return JSON (API-ish) instead of redirecting HTML views.
    Controlled by decorator args, but this helps auto-detect.
    """
    accept = request.META.get("HTTP_ACCEPT", "")
    xrw    = request.META.get("HTTP_X_REQUESTED_WITH", "")
    return "application/json" in accept or xrw == "XMLHttpRequest"


def _deny(
    request: HttpRequest,
    *,
    message: Optional[str],
    redirect_name: Optional[str],
    status_code: int = 403,
    as_json: Optional[bool] = None,
) -> HttpResponse:
    if message:
        try:
            messages.error(request, message)
        except Exception:
            pass

    use_json = _wants_json(request) if as_json is None else as_json

    if use_json:
        payload: Dict[str, Any] = {
            "ok": False,
            "detail": message or "Forbidden",
        }
        return JsonResponse(payload, status=status_code)

    if redirect_name:
        try:
            return redirect(redirect_name)
        except Exception:
            # fall back to 403 if redirect fails
            return HttpResponseForbidden(message or "Forbidden")

    return HttpResponseForbidden(message or "Forbidden")


def _active_sub(request: HttpRequest) -> Optional[Subscription]:
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return None
    return get_current_subscription(user_id=user.id)


# ===========================
# Decorators
# ===========================

def require_subscription(
    *,
    redirect_name: str = "subscriptions:subscription",
    as_json: Optional[bool] = None,
    allow_staff_bypass: bool = True,
) -> Callable:
    """
    Enforce that the user has an active/current subscription (any package).

    Options:
      - redirect_name: URL name to send HTML users to.
      - as_json: force JSON response (True/False). If None, auto-detect by headers.
      - allow_staff_bypass: let is_staff through even without subscription.
    """
    def decorator(view_func: Callable) -> Callable:
        @functools.wraps(view_func)
        def _wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            u = getattr(request, "user", None)
            if not u or not u.is_authenticated:
                return _deny(request, message="Please sign in.", redirect_name=redirect_name, status_code=401, as_json=as_json)

            if allow_staff_bypass and getattr(u, "is_staff", False):
                return view_func(request, *args, **kwargs)

            sub = _active_sub(request)
            if not sub or not sub.is_current:
                return _deny(request, message="You need an active subscription to access this feature.", redirect_name=redirect_name, as_json=as_json)

            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


def require_package(
    *allowed_keys: str,
    redirect_name: str = "subscriptions:subscription",
    as_json: Optional[bool] = None,
    allow_staff_bypass: bool = True,
) -> Callable:
    """
    Enforce that the user’s package key is in allowed_keys.

    Usage:
        @require_package(Package.KEY_BUSINESS, Package.KEY_BUSINESS_PLUS)
    """
    allowed = set(allowed_keys)

    def decorator(view_func: Callable) -> Callable:
        @functools.wraps(view_func)
        def _wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            u = getattr(request, "user", None)
            if not u or not u.is_authenticated:
                return _deny(request, message="Please sign in.", redirect_name=redirect_name, status_code=401, as_json=as_json)

            if allow_staff_bypass and getattr(u, "is_staff", False):
                return view_func(request, *args, **kwargs)

            sub = _active_sub(request)
            if not sub or not sub.is_current:
                return _deny(request, message="You need an active subscription to access this feature.", redirect_name=redirect_name, as_json=as_json)

            if sub.package.key not in allowed:
                msg = f"Your plan ({sub.package.name}) does not include this feature."
                return _deny(request, message=msg, redirect_name=redirect_name, as_json=as_json)

            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


def require_billing_cycle(
    cycle: Literal["monthly", "annual"],
    *,
    redirect_name: str = "subscriptions:subscription",
    as_json: Optional[bool] = None,
    allow_staff_bypass: bool = True,
) -> Callable:
    """
    Enforce a specific billing cycle (useful if some features are only for annual, etc.).
    """
    def decorator(view_func: Callable) -> Callable:
        @functools.wraps(view_func)
        def _wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            u = getattr(request, "user", None)
            if not u or not u.is_authenticated:
                return _deny(request, message="Please sign in.", redirect_name=redirect_name, status_code=401, as_json=as_json)

            if allow_staff_bypass and getattr(u, "is_staff", False):
                return view_func(request, *args, **kwargs)

            sub = _active_sub(request)
            if not sub or not sub.is_current:
                return _deny(request, message="You need an active subscription to access this feature.", redirect_name=redirect_name, as_json=as_json)

            if sub.billing_cycle != cycle:
                return _deny(request, message=f"This feature requires a {cycle} subscription.", redirect_name=redirect_name, as_json=as_json)

            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


def require_active_or_grace(
    grace_days: int = 0,
    *,
    redirect_name: str = "subscriptions:subscription",
    as_json: Optional[bool] = None,
    allow_staff_bypass: bool = True,
) -> Callable:
    """
    Allow access if active, OR if within a post-expiry grace window (e.g., 3 days).
    Useful for giving users time to update payment details.
    """
    grace = timedelta(days=max(0, grace_days))

    def decorator(view_func: Callable) -> Callable:
        @functools.wraps(view_func)
        def _wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            u = getattr(request, "user", None)
            if not u or not u.is_authenticated:
                return _deny(request, message="Please sign in.", redirect_name=redirect_name, status_code=401, as_json=as_json)

            if allow_staff_bypass and getattr(u, "is_staff", False):
                return view_func(request, *args, **kwargs)

            sub = _active_sub(request)
            if not sub:
                return _deny(request, message="You need an active subscription to access this feature.", redirect_name=redirect_name, as_json=as_json)

            if sub.is_current:
                return view_func(request, *args, **kwargs)

            # if not current: allow grace if there *was* a period and it ended recently
            if sub.current_period_end and (now() - sub.current_period_end) <= grace:
                return view_func(request, *args, **kwargs)

            return _deny(request, message="Your subscription has expired.", redirect_name=redirect_name, as_json=as_json)
        return _wrapped
    return decorator


def require_quota(
    quota_key: str,
    *,
    redirect_name: str = "subscriptions:subscription",
    as_json: Optional[bool] = None,
    allow_staff_bypass: bool = True,
    # You can inject a usage getter for testing / custom models:
    get_usage: Optional[Callable[[Subscription, str, HttpRequest], int]] = None,
) -> Callable:
    """
    Check that the user has quota remaining (from Package.quotas JSON).
    If quota is not defined for the plan → allow by default.

    Example plan quotas:
        {"included":{"messages":2000}, "overage":{"msg_per_unit_pence":1}}

    Provide get_usage(sub, quota_key, request) -> int to read your usage table.
    """
    def default_usage(sub: Subscription, key: str, request: HttpRequest) -> int:
        # placeholder; you should wire your own model (e.g., MessageUsage)
        return 0

    usage_fn = get_usage or default_usage

    def decorator(view_func: Callable) -> Callable:
        @functools.wraps(view_func)
        def _wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            u = getattr(request, "user", None)
            if not u or not u.is_authenticated:
                return _deny(request, message="Please sign in.", redirect_name=redirect_name, status_code=401, as_json=as_json)

            if allow_staff_bypass and getattr(u, "is_staff", False):
                return view_func(request, *args, **kwargs)

            sub = _active_sub(request)
            if not sub or not sub.is_current:
                return _deny(request, message="You need an active subscription to access this feature.", redirect_name=redirect_name, as_json=as_json)

            included = (sub.package.quotas or {}).get("included", {}) or {}
            limit = included.get(quota_key)

            # If quota not defined → allow
            if limit is None:
                return view_func(request, *args, **kwargs)

            try:
                used = usage_fn(sub, quota_key, request)
            except Exception as e:
                logger.exception("quota usage lookup failed: %s", e)
                # Be conservative: allow, or flip to deny — here we allow to avoid blocking legit users
                used = 0

            if used >= int(limit):
                return _deny(
                    request,
                    message=f"Quota exceeded for {quota_key}. Please upgrade your plan.",
                    redirect_name=redirect_name,
                    as_json=as_json,
                )

            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator
