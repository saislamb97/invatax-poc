# billing/views.py
from __future__ import annotations

import datetime
import logging
from decimal import Decimal
from typing import Optional, Tuple, Dict, Any

import stripe
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.timezone import make_aware
from django.views.decorators.csrf import csrf_exempt
from allauth.account.decorators import login_required, verified_email_required

from .emails import SubscriptionMailer
from .forms import CheckoutForm, BillingPortalForm
from .models import Package, Subscription

logger = logging.getLogger(__name__)

User = get_user_model()
stripe.api_key = settings.STRIPE_SECRET_KEY
BASE_URL = getattr(settings, "BASE_URL", getattr(settings, "BASE_URL", "http://127.0.0.1:8000")).rstrip("/")
STRIPE_WEBHOOK_SECRET = settings.STRIPE_WEBHOOK_SECRET


# =========================
# Helpers
# =========================

def _ts_to_aware(ts: Optional[int]) -> Optional[datetime.datetime]:
    if not ts:
        return None
    return make_aware(datetime.datetime.fromtimestamp(ts))


def _find_package_and_cycle_by_price_id(price_id: str) -> Tuple[Optional[Package], Optional[str]]:
    if not price_id:
        return None, None

    pkg = Package.objects.filter(stripe_price_ids__monthly=price_id).first()
    if pkg:
        return pkg, Package.CYCLE_MONTHLY

    pkg = Package.objects.filter(stripe_price_ids__annual=price_id).first()
    if pkg:
        return pkg, Package.CYCLE_ANNUAL

    return None, None


def _packages_payload(packages_qs) -> Dict[str, Any]:
    """
    Structure all plan info for templates (and JSON if needed):
      {
        "<key>": {
          "name": "...",
          "prices": {"monthly": Decimal, "annual": Decimal|None},
          "stripe": {"monthly": "...", "annual": "..."},
          "quotas": {"voice_minutes":..., "messages":..., "agents":..., "training_mb":...},
          "overage": {"voice_per_min_pence":..., "msg_per_unit_pence":...},
          "period_days": {"monthly": 30, "annual": 365}
        },
        ...
      }
    """
    out: Dict[str, Any] = {}
    for p in packages_qs:
        quotas = p.quotas or {}
        included = quotas.get("included", {}) or {}
        overage = quotas.get("overage", {}) or {}
        out[p.key] = {
            "name": p.name,
            "prices": {
                "monthly": p.price_for_cycle(Package.CYCLE_MONTHLY),
                "annual": p.price_for_cycle(Package.CYCLE_ANNUAL),
            },
            "stripe": p.stripe_price_ids or {},
            "quotas": included,
            "overage": overage,
            "period_days": {
                "monthly": p.monthly_duration_days,
                "annual": p.annual_duration_days,
            },
        }
    return out


# =========================
# Subscription Overview
# =========================

@login_required
@verified_email_required
def SubscriptionView(request):
    user = request.user
    history = Subscription.objects.filter(user=user).select_related("package").order_by("-created_at")
    active = next((s for s in history if s.status == Subscription.STATUS_ACTIVE), None)
    packages = Package.objects.all().order_by("monthly_price")

    # success/cancel banners
    if request.GET.get("success") == "true":
        messages.success(request, "Subscription completed successfully! 🎉")
    elif request.GET.get("cancel") == "true":
        messages.error(request, "Subscription process was canceled.")

    context = {
        "user": user,
        "active_subscription": active,
        "subscription_history": history,
        "packages": _packages_payload(packages),  # ← dynamic values for your template/JS
        "CYCLE_MONTHLY": Package.CYCLE_MONTHLY,
        "CYCLE_ANNUAL": Package.CYCLE_ANNUAL,
        "checkout_form": CheckoutForm(),           # convenience if you post from this page
        "portal_form": BillingPortalForm(),
    }
    return render(request, "subscription.html", context)


# =========================
# Checkout
# =========================

@login_required
@verified_email_required
def CheckoutView(request):
    if request.method != "POST":
        messages.error(request, "Invalid request.")
        return redirect("billing:subscription")

    form = CheckoutForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please select a plan.")
        return redirect("billing:subscription")

    user = request.user
    price_id = form.cleaned_data.get("price_id")
    package_key = form.cleaned_data.get("package_key")
    cycle = form.cleaned_data.get("cycle")

    # Resolve either by price or (package_key + cycle)
    if price_id:
        package, billing_cycle = _find_package_and_cycle_by_price_id(price_id)
        if not package or not billing_cycle:
            messages.error(request, "Invalid plan selection.")
            return redirect("billing:subscription")
        selected_price_id = price_id
    else:
        package = Package.objects.filter(key=package_key).first()
        if not package:
            messages.error(request, "Plan not found.")
            return redirect("billing:subscription")
        selected_price_id = (package.stripe_price_ids or {}).get(cycle) or (package.stripe_price_ids or {}).get("monthly")
        if not selected_price_id:
            messages.error(request, "This plan is not purchasable right now.")
            return redirect("billing:subscription")

    # Prevent creating a second active sub
    if Subscription.objects.filter(user=user, status=Subscription.STATUS_ACTIVE).exists():
        messages.warning(request, "You already have an active subscription.")
        return redirect("billing:subscription")

    try:
        session = stripe.checkout.Session.create(
            line_items=[{"price": selected_price_id, "quantity": 1}] if selected_price_id else [],
            mode="subscription",  # keep consistent;
            customer_email=user.email,
            success_url=f"{BASE_URL}{reverse('billing:subscription')}?success=true",
            cancel_url=f"{BASE_URL}{reverse('billing:subscription')}?cancel=true",
            metadata={
                "user_id": str(user.id),
                "package_key": package.key,
                "billing_cycle": billing_cycle,
            },
        )
        return redirect(session.url, code=303)
    except stripe.error.StripeError as e:
        logger.exception("Stripe error during checkout: %s", e)
        messages.error(request, "We couldn’t start checkout. Please try again.")
        return redirect("billing:subscription")


# =========================
# Billing Portal
# =========================

@login_required
@verified_email_required
def CustomerView(request):
    if request.method != "POST":
        messages.error(request, "Invalid request.")
        return redirect("billing:subscription")

    form = BillingPortalForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Missing subscription id.")
        return redirect("billing:subscription")

    subscription_id = form.cleaned_data["subscription_id"]
    sub = Subscription.objects.filter(user=request.user, stripe_subscription_id=subscription_id).first()
    if not sub or not sub.stripe_customer_id:
        messages.error(request, "Subscription not found.")
        return redirect("billing:subscription")

    try:
        session = stripe.billing_portal.Session.create(
            customer=sub.stripe_customer_id,
            return_url=f"{BASE_URL}{reverse('billing:subscription')}",
        )
        return redirect(session.url)
    except stripe.error.StripeError as e:
        logger.exception("Stripe portal error: %s", e)
        messages.error(request, "Unable to open billing portal right now.")
        return redirect("billing:subscription")


# =========================
# Stripe Webhook
# =========================

@csrf_exempt
def WebhookView(request):
    payload = request.body
    sig_header = request.META.get("HTTP_STRIPE_SIGNATURE")
    try:
        event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.error.SignatureVerificationError):
        return HttpResponse(status=400)

    event_type = event.get("type")
    data = event.get("data", {}).get("object", {})

    def update_sub_period(sub: Subscription, stripe_sub: dict) -> None:
        sub.current_period_start = _ts_to_aware(stripe_sub.get("current_period_start"))
        sub.current_period_end = _ts_to_aware(stripe_sub.get("current_period_end"))

    try:
        if event_type == "checkout.session.completed":
            md = data.get("metadata", {}) or {}
            user_id = md.get("user_id")
            package_key = md.get("package_key")
            billing_cycle = md.get("billing_cycle")
            stripe_subscription_id = data.get("subscription")
            stripe_customer_id = data.get("customer")

            if not (user_id and package_key and stripe_subscription_id and stripe_customer_id):
                return HttpResponse(status=400)

            user = User.objects.get(id=user_id)
            package = Package.objects.get(key=package_key)

            # Deactivate previous actives (simple policy)
            Subscription.objects.filter(user=user, status=Subscription.STATUS_ACTIVE).update(
                status=Subscription.STATUS_EXPIRED
            )

            stripe_sub = stripe.Subscription.retrieve(stripe_subscription_id)

            # lock price & store the exact price id
            if billing_cycle == Subscription.CYCLE_ANNUAL:
                locked = package.price_for_cycle(Package.CYCLE_ANNUAL)
            else:
                locked = package.price_for_cycle(Package.CYCLE_MONTHLY)

            price_id_used = None
            try:
                # If there is one item, capture its price id (most setups)
                items = stripe_sub.get("items", {}).get("data", [])
                if items:
                    price_id_used = items[0].get("price", {}).get("id")
            except Exception:
                pass

            sub = Subscription.objects.create(
                user=user,
                package=package,
                billing_cycle=billing_cycle if billing_cycle in (Subscription.CYCLE_MONTHLY, Subscription.CYCLE_ANNUAL) else Subscription.CYCLE_MONTHLY,
                price_locked=locked,
                stripe_price_id=price_id_used,
                stripe_subscription_id=stripe_subscription_id,
                stripe_customer_id=stripe_customer_id,
                status=Subscription.STATUS_ACTIVE,
            )
            update_sub_period(sub, stripe_sub)
            sub.save(update_fields=["current_period_start", "current_period_end", "renewed_at"])

            SubscriptionMailer(user).created(sub)

        elif event_type == "customer.subscription.updated":
            sub_id = data.get("id")
            sub = Subscription.objects.filter(stripe_subscription_id=sub_id).first()
            if not sub:
                return HttpResponse(status=200)

            update_sub_period(sub, data)
            cancel_at_period_end = data.get("cancel_at_period_end", False)
            sub.status = Subscription.STATUS_ACTIVE
            sub.pending_cancellation = bool(cancel_at_period_end)
            sub.save(update_fields=["status", "pending_cancellation", "current_period_start", "current_period_end", "renewed_at"])
            SubscriptionMailer(sub.user).updated(sub)

        elif event_type == "invoice.paid":
            sub_id = data.get("subscription")
            sub = Subscription.objects.filter(stripe_subscription_id=sub_id).first()
            if sub:
                stripe_sub = stripe.Subscription.retrieve(sub_id)
                update_sub_period(sub, stripe_sub)
                sub.status = Subscription.STATUS_ACTIVE
                sub.pending_cancellation = False
                sub.save(update_fields=["status", "pending_cancellation", "current_period_start", "current_period_end", "renewed_at"])
                SubscriptionMailer(sub.user).renewal_paid(sub)

        elif event_type == "invoice.payment_failed":
            sub_id = data.get("subscription")
            sub = Subscription.objects.filter(stripe_subscription_id=sub_id).first()
            if sub:
                sub.status = Subscription.STATUS_CANCELLED
                sub.pending_cancellation = False
                sub.save(update_fields=["status", "pending_cancellation", "renewed_at"])
                SubscriptionMailer(sub.user).payment_failed(sub)

        elif event_type == "customer.subscription.deleted":
            sub_id = data.get("id")
            sub = Subscription.objects.filter(stripe_subscription_id=sub_id).first()
            if sub:
                sub.status = Subscription.STATUS_CANCELLED
                sub.pending_cancellation = False
                sub.save(update_fields=["status", "pending_cancellation", "renewed_at"])
                SubscriptionMailer(sub.user).deleted(sub)

        else:
            logger.info("Unhandled Stripe event: %s", event_type)

    except Exception as e:
        logger.exception("Webhook error: %s", e)
        return HttpResponse(status=500)

    return HttpResponse(status=200)
