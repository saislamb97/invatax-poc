# billing/models.py
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal
from typing import Optional, TypedDict

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

logger = logging.getLogger(__name__)
CACHE_TTL = int(getattr(settings, "CACHE_TTL", 600))


# -----------------------------
# Cache helpers (match your agent style)
# -----------------------------
def _ck(*parts: object | None) -> str:
    return ":".join(str(p) for p in parts if p is not None)


class CacheMixin(models.Model):
    class Meta:
        abstract = True

    @property
    def cache_key(self) -> str:
        """Override in subclasses."""
        return _ck(self.__class__.__name__.lower(), self.pk)

    def cache_write(self) -> None:
        cache.set(self.cache_key, self, timeout=CACHE_TTL)

    def cache_delete(self) -> None:
        cache.delete(self.cache_key)

    def save(self, *args, **kwargs):
        out = super().save(*args, **kwargs)
        self.cache_write()
        return out

    def delete(self, *args, **kwargs):
        self.cache_delete()
        return super().delete(*args, **kwargs)


# -----------------------------
# Typed JSON shapes (light safety)
# -----------------------------
class IncludedDict(TypedDict, total=False):
    voice_minutes: int
    messages: int
    agents: int
    training_mb: int


class OverageDict(TypedDict, total=False):
    voice_per_min_pence: float  # allow decimals like 4.5
    msg_per_unit_pence: float   # allow decimals like 0.8


class QuotasDict(TypedDict, total=False):
    included: IncludedDict
    overage: OverageDict


# ======================================================
# Package (plan)
# Keys **match your template** data-plan: starter, business, business-plus
# ======================================================
class Package(CacheMixin, models.Model):
    KEY_STARTER = "starter"
    KEY_BUSINESS = "business"
    KEY_BUSINESS_PLUS = "business-plus"  # important: hyphen to match template

    KEY_CHOICES = [
        (KEY_STARTER, "Starter"),
        (KEY_BUSINESS, "Business"),
        (KEY_BUSINESS_PLUS, "Business Plus"),
    ]

    CYCLE_MONTHLY = "monthly"
    CYCLE_ANNUAL = "annual"

    key = models.CharField(max_length=32, choices=KEY_CHOICES, unique=True, db_index=True)
    name = models.CharField(max_length=64)

    # Feature bullets used by UI (optional)
    description = models.JSONField(default=list, blank=True)

    # Recurring pricing
    monthly_price = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    # If absent, annual computed via annual_discount_rate below
    annual_price = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)

    # 10% annual discount rule used by UI; we encode server-side too
    annual_discount_rate = models.DecimalField(max_digits=4, decimal_places=3, default=Decimal("0.10"))

    # Stripe recurring price IDs (e.g. {"monthly": "...", "annual": "..."})
    stripe_price_ids = models.JSONField(default=dict, blank=True)

    # Quotas & overage used by UI/backend
    # Example:
    # {"included": {"voice_minutes":200, "messages":2000, "agents":2, "training_mb":100},
    #  "overage": {"voice_per_min_pence":5, "msg_per_unit_pence":1}}
    quotas = models.JSONField(default=dict, blank=True)

    # Period configs (local computation; Stripe webhooks remain source of truth)
    monthly_duration_days = models.PositiveIntegerField(default=30)
    annual_duration_days = models.PositiveIntegerField(default=365)

    class Meta:
        ordering = ["monthly_price", "name"]
        indexes = [
            models.Index(fields=["key"]),
        ]

    def __str__(self) -> str:
        return self.name

    # ----- Cache key -----
    @property
    def cache_key(self) -> str:
        # Allow fast fetch by both key and pk
        return _ck("package", self.key)

    # ----- Helpers -----
    def stripe_price_id_for(self, cycle: str) -> Optional[str]:
        return (self.stripe_price_ids or {}).get(cycle)

    def duration_for(self, cycle: str) -> Optional[timedelta]:
        if cycle == self.CYCLE_ANNUAL:
            return timedelta(days=self.annual_duration_days)
        return timedelta(days=self.monthly_duration_days)

    def computed_annual_price(self) -> Decimal:
        if self.annual_price is not None:
            return self.annual_price
        base = (self.monthly_price or Decimal("0.00")) * Decimal(12)
        rate = self.annual_discount_rate or Decimal("0.00")
        return (base * (Decimal("1.00") - rate)).quantize(Decimal("0.01"))

    def price_for_cycle(self, cycle: str) -> Decimal:
        return self.computed_annual_price() if cycle == self.CYCLE_ANNUAL else (self.monthly_price or Decimal("0.00"))

    def clean(self):
        super().clean()
        if self.quotas and not isinstance(self.quotas, dict):
            raise ValidationError({"quotas": "Must be an object with 'included' and 'overage'."})
        if isinstance(self.quotas, dict):
            if "included" in self.quotas and not isinstance(self.quotas["included"], dict):
                raise ValidationError({"quotas": "'included' must be an object."})
            if "overage" in self.quotas and not isinstance(self.quotas["overage"], dict):
                raise ValidationError({"quotas": "'overage' must be an object."})


# ======================================================
# Top-ups (one-time Stripe prices)
# ======================================================
class TopUpPrice(CacheMixin, models.Model):
    KIND_VOICE = "voice"
    KIND_MESSAGES = "messages"
    KIND_CHOICES = [
        (KIND_VOICE, "Voice"),
        (KIND_MESSAGES, "Messages"),
    ]

    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name="topups")
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    amount_gbp = models.DecimalField(max_digits=8, decimal_places=2)  # £5 / £10 / ...
    units = models.PositiveIntegerField(help_text="Units (minutes or messages).")

    stripe_price_id = models.CharField(max_length=128)

    class Meta:
        unique_together = [("package", "kind", "amount_gbp")]
        ordering = ["package__name", "kind", "amount_gbp"]
        indexes = [
            models.Index(fields=["package", "kind"]),
        ]

    def __str__(self) -> str:
        return f"{self.package.name} {self.kind}: £{self.amount_gbp} → +{self.units}"

    @property
    def cache_key(self) -> str:
        return _ck("topup", self.package.key, self.kind, self.amount_gbp)


# ======================================================
# Subscription (per user)
# ======================================================
class Subscription(CacheMixin, models.Model):
    STATUS_ACTIVE = "ACTIVE"
    STATUS_CANCELLED = "CANCELLED"
    STATUS_EXPIRED = "EXPIRED"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_EXPIRED, "Expired"),
    ]

    CYCLE_MONTHLY = Package.CYCLE_MONTHLY
    CYCLE_ANNUAL = Package.CYCLE_ANNUAL
    BILLING_CHOICES = [
        (CYCLE_MONTHLY, "Monthly"),
        (CYCLE_ANNUAL, "Annual"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscriptions"
    )
    package = models.ForeignKey(Package, on_delete=models.PROTECT, related_name="subscriptions")
    billing_cycle = models.CharField(max_length=16, choices=BILLING_CHOICES, default=CYCLE_MONTHLY)

    # Stripe refs
    price_locked = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0.00"))
    stripe_price_id = models.CharField(max_length=128, blank=True, null=True)
    stripe_subscription_id = models.CharField(max_length=128, blank=True, null=True)
    stripe_customer_id = models.CharField(max_length=128, blank=True, null=True)

    # Lifecycle
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    pending_cancellation = models.BooleanField(default=False)

    # Periods
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    renewed_at = models.DateTimeField(auto_now=True)
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "status"]),
            models.Index(fields=["stripe_subscription_id"]),
        ]

    def __str__(self) -> str:
        return f"{self.user} — {self.package.name} [{self.billing_cycle}]"

    @property
    def cache_key(self) -> str:
        # Most common lookups are by id and by user current
        return _ck("subscription", self.pk)

    # ---------- derived ----------
    @property
    def is_current(self) -> bool:
        if self.status != self.STATUS_ACTIVE:
            return False
        if not self.current_period_end:
            return False
        return self.current_period_end >= timezone.now()

    @property
    def days_remaining(self) -> int:
        if not self.current_period_end or self.current_period_end < timezone.now():
            return 0
        return (self.current_period_end - timezone.now()).days

    # ---------- logic ----------
    def _compute_period(self) -> None:
        now = timezone.now()
        self.current_period_start = now

        cycle = (
            self.billing_cycle if self.billing_cycle in (self.CYCLE_MONTHLY, self.CYCLE_ANNUAL)
            else self.CYCLE_MONTHLY
        )
        delta = self.package.duration_for(cycle) or timedelta(days=30)
        self.current_period_end = now + delta

    def save(self, *args, **kwargs):
        creating = self.pk is None
        if creating:
            # lock price
            if self.billing_cycle == self.CYCLE_ANNUAL:
                self.price_locked = self.package.price_for_cycle(Package.CYCLE_ANNUAL)
            else:
                self.price_locked = self.package.price_for_cycle(Package.CYCLE_MONTHLY)

            # record the exact price id chosen (if configured)
            self.stripe_price_id = self.package.stripe_price_id_for(self.billing_cycle)

            self._compute_period()

        out = super().save(*args, **kwargs)

        # also warm a per-user cache key for "current subscription"
        try:
            cache.set(_ck("subscription:current", self.user_id), self, timeout=CACHE_TTL)
        except Exception:
            pass

        # write object cache
        self.cache_write()
        return out

    def delete(self, *args, **kwargs):
        # drop per-user current cache if this sub is cached there
        try:
            current = cache.get(_ck("subscription:current", self.user_id))
            if current and current.pk == self.pk:
                cache.delete(_ck("subscription:current", self.user_id))
        except Exception:
            pass
        return super().delete(*args, **kwargs)
