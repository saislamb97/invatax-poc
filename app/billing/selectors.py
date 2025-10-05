# billing/selectors.py
from __future__ import annotations

from decimal import Decimal
from typing import Optional, List, Iterable, Literal

from django.conf import settings
from django.core.cache import cache
from django.db.models import Prefetch, QuerySet

from .models import Package, TopUpPrice, Subscription

CACHE_TTL = int(getattr(settings, "CACHE_TTL", 600))

# small helpers for consistent cache keys
def _ck(*parts: object | None) -> str:
    return ":".join(str(p) for p in parts if p is not None)


# -----------------------------
# Packages
# -----------------------------

def get_package_by_key(key: str) -> Optional[Package]:
    """Fast, cache-first package fetch by plan key (starter, business, business-plus)."""
    ckey = _ck("package", key)
    obj = cache.get(ckey)
    if obj:
        return obj

    try:
        obj = (
            Package.objects
            .select_related()
            .get(key=key)
        )
        cache.set(ckey, obj, timeout=CACHE_TTL)
        return obj
    except Package.DoesNotExist:
        return None


def get_all_packages() -> List[Package]:
    """List packages in default ordering; cached as a list."""
    ckey = _ck("package:list", "all")
    lst = cache.get(ckey)
    if lst is not None:
        return lst

    qs: QuerySet[Package] = Package.objects.all()

    lst = list(qs)
    cache.set(ckey, lst, timeout=CACHE_TTL)
    return lst


def get_package_prices(key: str) -> Optional[dict]:
    """
    Convenience: return a simple dict of display prices for UI/server emails:
    { "monthly": Decimal, "annual": Decimal, "stripe": {"monthly": id?, "annual": id?} }
    """
    pkg = get_package_by_key(key)
    if not pkg:
        return None
    return {
        "monthly": pkg.price_for_cycle(Package.CYCLE_MONTHLY),
        "annual": pkg.price_for_cycle(Package.CYCLE_ANNUAL),
        "stripe": pkg.stripe_price_ids or {},
    }


# -----------------------------
# Top-ups
# -----------------------------

TopupKind = Literal["voice", "messages"]

def get_topups_for_package(key: str, kind: Optional[TopupKind] = None) -> List[TopUpPrice]:
    """
    Return all top-ups for a package (optionally filtered by kind).
    Cached per (package, kind).
    """
    ckey = _ck("topup:list", key, kind or "all")
    lst = cache.get(ckey)
    if lst is not None:
        return lst

    pkg = get_package_by_key(key)
    if not pkg:
        return []

    qs: QuerySet[TopUpPrice] = TopUpPrice.objects.filter(package=pkg)
    if kind:
        qs = qs.filter(kind=kind)
    lst = list(qs.order_by("kind", "amount_gbp"))
    cache.set(ckey, lst, timeout=CACHE_TTL)
    return lst


def resolve_topup_price_id(key: str, kind: TopupKind, amount_gbp: float | int | str) -> Optional[str]:
    """
    Find the Stripe one-time price id for (package, kind, amount).
    """
    amount_str = f"{amount_gbp}"
    # use list cache above to avoid per-row queries
    for t in get_topups_for_package(key, kind):
        if str(t.amount_gbp) == amount_str or float(t.amount_gbp) == float(amount_gbp):
            return t.stripe_price_id
    return None


# -----------------------------
# Subscriptions
# -----------------------------

def get_current_subscription(user_id: int) -> Optional[Subscription]:
    """
    Return the most recent ACTIVE subscription for a user.
    Cached under 'subscription:current:<user_id>'.
    """
    ckey = _ck("subscription:current", user_id)
    sub = cache.get(ckey)
    if sub:
        # sanity: ensure it's still active/current
        return sub if sub.is_current else None

    qs: QuerySet[Subscription] = (
        Subscription.objects
        .select_related("package", "user")
        .filter(user_id=user_id, status=Subscription.STATUS_ACTIVE)
        .order_by("-created_at")
    )
    sub = qs.first()
    if sub:
        cache.set(ckey, sub, timeout=CACHE_TTL)
    return sub


def get_subscriptions_for_user(user_id: int, active_only: bool = False) -> List[Subscription]:
    """
    Return all subscriptions for user (optionally only ACTIVE).
    Cached as a list snapshot.
    """
    ckey = _ck("subscription:list", user_id, "active" if active_only else "all")
    lst = cache.get(ckey)
    if lst is not None:
        return lst

    qs: QuerySet[Subscription] = (
        Subscription.objects
        .select_related("package")
        .filter(user_id=user_id)
        .order_by("-created_at")
    )
    if active_only:
        qs = qs.filter(status=Subscription.STATUS_ACTIVE)

    lst = list(qs)
    cache.set(ckey, lst, timeout=CACHE_TTL)
    return lst


# -----------------------------
# Pricing helpers
# -----------------------------

Cycle = Literal["monthly", "annual"]

def resolve_recurring_price_id(key: str, cycle: Cycle) -> Optional[str]:
    """
    Return the Stripe recurring price id for a package cycle.
    If annual id is missing (you use coupons), this may be None.
    """
    pkg = get_package_by_key(key)
    if not pkg:
        return None
    return pkg.stripe_price_id_for(cycle)


def compute_recurring_amount(key: str, cycle: Cycle) -> Optional[Decimal]:
    """
    Server-side amount used for locking/billing emails.
    """
    pkg = get_package_by_key(key)
    if not pkg:
        return None
    if cycle == "annual":
        return pkg.price_for_cycle(Package.CYCLE_ANNUAL)
    return pkg.price_for_cycle(Package.CYCLE_MONTHLY)
