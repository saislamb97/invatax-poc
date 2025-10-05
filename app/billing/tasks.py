from __future__ import annotations

import logging
from typing import Iterable

from celery import shared_task
from django.core.cache import cache
from django.db.models import Q, F
from django.utils import timezone

from .models import Subscription

logger = logging.getLogger(__name__)

# ---------- Lock & cooldown ----------
LOCK_KEY_HOURLY   = "billing:update_subscriptions:lock"
LOCK_KEY_DAILY    = "billing:daily_maintenance:lock"
COOLDOWN_HOURLY_S = 60          # avoid rapid duplicate dispatches
COOLDOWN_DAILY_S  = 60 * 60     # avoid duplicate daily dispatches
LOCK_EXPIRE_S     = 60          # short lock to avoid overlaps

RECENT_SUFFIX     = ":recent"


def _acquire_lock(lock_key: str, ttl: int) -> bool:
    """
    Use cache.add so only the first caller wins. (Atomic in most backends.)
    """
    try:
        return cache.add(lock_key, True, timeout=ttl)
    except Exception:
        # best-effort; if cache backend misbehaves, don't block the task
        logger.exception("[billing] lock acquire error; proceeding without lock")
        return True


def _cooldown_ok(lock_key: str, cooldown_s: int) -> bool:
    """
    Prevent noisy triggers from enqueueing repeatedly.
    """
    recent_key = f"{lock_key}{RECENT_SUFFIX}"
    if cache.get(recent_key):
        return False
    cache.set(recent_key, True, timeout=cooldown_s)
    return True


# =========================================================
# Periodic: HOURLY — expire/cancel subs that passed end date
# =========================================================

@shared_task(bind=True, max_retries=3, default_retry_delay=10, ignore_result=True)
def update_subscription_statuses(self) -> None:
    """
    Hourly: mark ACTIVE subscriptions as EXPIRED if past current_period_end.
    If pending_cancellation=True and past end, mark CANCELLED.
    """
    now = timezone.now()

    qs = (
        Subscription.objects
        .filter(status=Subscription.STATUS_ACTIVE)
        .exclude(current_period_end__isnull=True)
    )

    # Past end → CANCELLED if pending_cancellation else EXPIRED
    expired_q = qs.filter(current_period_end__lt=now, pending_cancellation=False)
    cancelled_q = qs.filter(current_period_end__lt=now, pending_cancellation=True)

    expired = expired_q.update(status=Subscription.STATUS_EXPIRED)
    cancelled = cancelled_q.update(status=Subscription.STATUS_CANCELLED)

    logger.info(
        "[billing] update_subscription_statuses: expired=%s, cancelled=%s",
        expired, cancelled
    )


def trigger_subscription_update(*, force: bool = False, hourly: bool = True) -> bool:
    """
    Lightweight gate to dispatch the hourly updater from HTTP or signals.
    Uses a small lock + cooldown to prevent duplicate queues under load.
    """
    lock_key = LOCK_KEY_HOURLY if hourly else LOCK_KEY_DAILY
    cooldown = COOLDOWN_HOURLY_S if hourly else COOLDOWN_DAILY_S

    if not force and not _cooldown_ok(lock_key, cooldown):
        logger.info("[billing] skipped: triggered recently.")
        return False

    if not _acquire_lock(lock_key, LOCK_EXPIRE_S):
        logger.info("[billing] skipped: task already in progress.")
        return False

    try:
        update_subscription_statuses.delay()
        logger.info("[billing] dispatched update_subscription_statuses")
        return True
    except Exception as e:
        logger.exception("[billing] failed to enqueue update_subscription_statuses: %s", e)
        return False
    finally:
        cache.delete(lock_key)


# =========================================================
# Periodic: DAILY — safety/normalization maintenance
# =========================================================

@shared_task(bind=True, max_retries=3, default_retry_delay=10, ignore_result=True)
def daily_subscription_maintenance(self) -> None:
    """
    Daily: safety maintenance
    """
    fixed_cycle = 0
    recomputed  = 0

    # Recompute periods for active with null/invalid ends
    bad = (
        Subscription.objects
        .filter(status=Subscription.STATUS_ACTIVE)
        .filter(Q(current_period_end__isnull=True) | Q(current_period_end__lt=F("current_period_start")))
        .select_related("package")
    )

    # Iterate so we can call model helper and write specific fields
    for s in bad.iterator(chunk_size=200):
        s._compute_period()  # uses model helper
        s.save(update_fields=["current_period_start", "current_period_end", "renewed_at"])
        recomputed += 1

    logger.info(
        "[billing] daily_subscription_maintenance: fixed_cycle=%s, recomputed=%s",
        fixed_cycle, recomputed
    )
