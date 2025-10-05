from __future__ import annotations

import json
from decimal import Decimal
from typing import Dict, Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction

from billing.models import Package, TopUpPrice


# ---------- Defaults (match UI text + JS mappings) ----------

DEFAULT_QUOTAS: Dict[str, Dict[str, Any]] = {
    Package.KEY_STARTER: {
        "included": {"voice_minutes": 200, "messages": 2000, "agents": 2, "training_mb": 100},
        "overage": {"voice_per_min_pence": 5.0, "msg_per_unit_pence": 1.0},
    },
    Package.KEY_BUSINESS: {
        "included": {"voice_minutes": 600, "messages": 6000, "agents": 5, "training_mb": 500},
        "overage": {"voice_per_min_pence": 4.5, "msg_per_unit_pence": 0.8},
    },
    Package.KEY_BUSINESS_PLUS: {
        "included": {"voice_minutes": 2500, "messages": 20000, "agents": 10, "training_mb": 1000},
        "overage": {"voice_per_min_pence": 4.0, "msg_per_unit_pence": 0.6},
    },
}

DEFAULT_PRICES: Dict[str, Dict[str, str | None]] = {
    Package.KEY_STARTER: {"monthly": "39.00", "annual": None},
    Package.KEY_BUSINESS: {"monthly": "99.00", "annual": None},
    Package.KEY_BUSINESS_PLUS: {"monthly": "299.00", "annual": None},
}

TOPUP_UNITS: Dict[str, Dict[str, Dict[int, int]]] = {
    "voice": {
        Package.KEY_STARTER:       {5: 100, 10: 200, 25: 500, 50: 1000, 100: 2000},
        Package.KEY_BUSINESS:      {5: 111, 10: 222, 25: 555, 50: 1111, 100: 2222},
        Package.KEY_BUSINESS_PLUS: {5: 125, 10: 250, 25: 625, 50: 1250, 100: 2500},
    },
    "messages": {
        Package.KEY_STARTER:       {5: 500, 10: 1000, 25: 2500, 50: 5000, 100: 10000},
        Package.KEY_BUSINESS:      {5: 625, 10: 1250, 25: 3125, 50: 6250, 100: 12500},
        Package.KEY_BUSINESS_PLUS: {5: 833, 10: 1666, 25: 4166, 50: 8333, 100: 16666},
    },
}

BILLING_SEED_PRICE_IDS: Dict[str, Dict[str, str]] = {
    "starter":       {"monthly": "price_starter_m", "annual": "price_starter_a"},
    "business":      {"monthly": "price_business_m", "annual": "price_business_a"},
    "business-plus": {"monthly": "price_busplus_m", "annual": "price_busplus_a"},
}

BILLING_SEED_TOPUP_PRICE_IDS: Dict[str, Dict[str, Dict[int, str]]] = {
    "voice": {
        "starter":       {5: "price_v_st_5", 10: "price_v_st_10", 25: "price_v_st_25", 50: "price_v_st_50", 100: "price_v_st_100"},
        "business":      {5: "price_v_b_5",  10: "price_v_b_10",  25: "price_v_b_25",  50: "price_v_b_50",  100: "price_v_b_100"},
        "business-plus": {5: "price_v_bp_5", 10: "price_v_bp_10", 25: "price_v_bp_25", 50: "price_v_bp_50", 100: "price_v_bp_100"},
    },
    "messages": {
        "starter":       {5: "price_m_st_5", 10: "price_m_st_10", 25: "price_m_st_25", 50: "price_m_st_50", 100: "price_m_st_100"},
        "business":      {5: "price_m_b_5",  10: "price_m_b_10",  25: "price_m_b_25",  50: "price_m_b_50",  100: "price_m_b_100"},
        "business-plus": {5: "price_m_bp_5", 10: "price_m_bp_10", 25: "price_m_bp_25", 50: "price_m_bp_50", 100: "price_m_bp_100"},
    },
}


# ---------- Helpers ----------

def safe_decimal(v: Any) -> str:
    """Ensure value is stored consistently as Decimal string."""
    d = Decimal(str(v))
    return f"{d:.2f}"


def stripe_ids_for_package(key: str) -> Dict[str, str]:
    ids = BILLING_SEED_PRICE_IDS.get(key, {})
    return {k: v for k, v in ids.items() if v}


def stripe_topup_id(kind: str, key: str, amount: int) -> str | None:
    return BILLING_SEED_TOPUP_PRICE_IDS.get(kind, {}).get(key, {}).get(amount)


# ---------- Command ----------

class Command(BaseCommand):
    help = "Seed billing data (Packages & TopUps). Idempotent; use --force to overwrite."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--force", action="store_true", help="Overwrite existing records.")
        parser.add_argument("--dry-run", action="store_true", help="Show changes without saving.")
        parser.add_argument("--print", action="store_true", help="Print JSON payload for templates.")

    def handle(self, *args, **opts) -> None:
        force, dry_run, do_print = opts["force"], opts["dry_run"], opts["print"]

        created, updated, topup_created, topup_skipped = 0, 0, 0, 0

        with transaction.atomic():
            # ----- Seed Packages -----
            for key, price_info in DEFAULT_PRICES.items():
                pkg, was_created = Package.objects.get_or_create(
                    key=key,
                    defaults={
                        "name": dict(Package.KEY_CHOICES).get(key, key.title()),
                        "monthly_price": safe_decimal(price_info["monthly"]),
                        "annual_price": safe_decimal(price_info["annual"]) if price_info["annual"] else None,
                        "quotas": DEFAULT_QUOTAS.get(key, {}),
                        "stripe_price_ids": stripe_ids_for_package(key),
                    },
                )

                if was_created:
                    created += 1
                    self.stdout.write(f"✅ Created Package[{key}]")
                else:
                    changed = self._update_package(pkg, price_info, force)
                    if changed:
                        updated += 1
                        if dry_run:
                            self.stdout.write(f"⚠️ Would update Package[{key}] (dry-run)")
                        else:
                            pkg.save()
                            self.stdout.write(f"✅ Updated Package[{key}]")

            # ----- Seed TopUps -----
            for kind, per_pkg in TOPUP_UNITS.items():
                for key, tiers in per_pkg.items():
                    pkg = Package.objects.filter(key=key).first()
                    if not pkg:
                        self.stdout.write(f"❌ Skipping TopUps: Package[{key}] missing")
                        continue

                    for amount, units in tiers.items():
                        stripe_id = stripe_topup_id(kind, key, amount)
                        obj, was_created = TopUpPrice.objects.get_or_create(
                            package=pkg,
                            kind=kind,
                            amount_gbp=safe_decimal(amount),
                            defaults={
                                "units": units,
                                "stripe_price_id": stripe_id or f"{key}:{kind}:{amount}",
                            },
                        )
                        if was_created:
                            topup_created += 1
                            self.stdout.write(f"✅ Created TopUp[{key}][{kind}] £{amount} → {units}")
                        else:
                            changed = self._update_topup(obj, units, stripe_id, force)
                            if changed:
                                if dry_run:
                                    self.stdout.write(f"⚠️ Would update TopUp[{key}][{kind}] £{amount} (dry-run)")
                                else:
                                    obj.save()
                                    self.stdout.write(f"✅ Updated TopUp[{key}][{kind}] £{amount}")
                            else:
                                topup_skipped += 1

            if dry_run:
                transaction.set_rollback(True)
                self.stdout.write("⚠️ Dry-run: rolled back changes.")

        self.stdout.write(f"📦 Packages → created: {created}, updated: {updated}")
        self.stdout.write(f"🔌 TopUps   → created: {topup_created}, unchanged: {topup_skipped}")

        if do_print:
            payload = self._build_payload()
            self.stdout.write(json.dumps(payload, indent=2, sort_keys=True))

    # ----- Internal helpers -----

    def _update_package(self, pkg: Package, price_info: Dict[str, Any], force: bool) -> bool:
        changed = False
        if force or not pkg.quotas:
            pkg.quotas = DEFAULT_QUOTAS.get(pkg.key, {})
            changed = True
        if force or not pkg.stripe_price_ids:
            pkg.stripe_price_ids = stripe_ids_for_package(pkg.key)
            changed = True
        return changed

    def _update_topup(self, obj: TopUpPrice, units: int, stripe_id: str | None, force: bool) -> bool:
        changed = False
        if force or obj.units != units:
            obj.units = units
            changed = True
        if (force or not obj.stripe_price_id) and stripe_id:
            obj.stripe_price_id = stripe_id
            changed = True
        return changed

    def _build_payload(self) -> Dict[str, Any]:
        data = {}
        for p in Package.objects.all().order_by("monthly_price", "name"):
            q = p.quotas or {}
            data[p.key] = {
                "name": p.name,
                "prices": {
                    "monthly": float(p.price_for_cycle(Package.CYCLE_MONTHLY)),
                    "annual": float(p.price_for_cycle(Package.CYCLE_ANNUAL)),
                },
                "stripe": p.stripe_price_ids or {},
                "quotas": q.get("included", {}),
                "overage": q.get("overage", {}),
                "period_days": {
                    "monthly": p.monthly_duration_days,
                    "annual": p.annual_duration_days,
                },
            }
        return data
