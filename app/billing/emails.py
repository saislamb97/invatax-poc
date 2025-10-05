# billing/emails.py
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional, Dict, Any, Tuple

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from .models import Subscription


# =========================
# Formatting helpers
# =========================

def _fmt_money(v: Optional[Decimal]) -> str:
    if v is None:
        return "—"
    try:
        return f"£{Decimal(v):.2f}"
    except Exception:
        return f"£{v}"

def _fmt_dt_iso(v) -> str:
    try:
        return v.strftime("%Y-%m-%d %H:%M") if v else "—"
    except Exception:
        return "—"

def _site_name() -> str:
    return getattr(settings, "SITE_NAME", getattr(settings, "PROJECT_NAME", "Our Service"))

def _brand_from_email() -> str:
    return getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@example.com")


# =========================
# Context model
# =========================

@dataclass
class MailContext:
    user_display: str
    package_name: str
    package_key: str
    billing_cycle: str
    price_locked_display: str
    current_period_start_display: str
    current_period_end_display: str
    stripe_subscription_id: Optional[str]
    stripe_customer_id: Optional[str]
    stripe_price_id: Optional[str]
    quotas: Dict[str, Any]
    overage: Dict[str, Any]
    site_name: str


# =========================
# Inline Templates
#   Each event has a subject, text, and html body.
#   You can customize copy right here.
# =========================

TEMPLATES: Dict[str, Dict[str, str]] = {
    "created": {
        "subject": "{site_name}: Your {package_name} subscription is active 🎉",
        "text": (
            "Hello {user_display},\n\n"
            "Your subscription has been created successfully.\n\n"
            "Plan: {package_name} ({billing_cycle})\n"
            "Price locked: {price_locked}\n"
            "Current period start: {cps}\n"
            "Current period end: {cpe}\n\n"
            "Included:\n"
            "  • Voice minutes: {q_voice}\n"
            "  • Messages: {q_msgs}\n"
            "  • Agents: {q_agents}\n"
            "  • Training: {q_train} MB\n\n"
            "Overage:\n"
            "  • Voice/min (pence): {ov_voice}\n"
            "  • Message (pence): {ov_msg}\n\n"
            "Thanks for choosing {site_name}!"
        ),
        "html": (
            "<h2>Welcome, {user_display} 🎉</h2>"
            "<p>Your <strong>{package_name}</strong> subscription ({billing_cycle}) is now active.</p>"
            "<ul>"
            "<li><strong>Price locked:</strong> {price_locked}</li>"
            "<li><strong>Current period:</strong> {cps} → {cpe}</li>"
            "</ul>"
            "<h3>Included</h3>"
            "<ul>"
            "<li>Voice minutes: {q_voice}</li>"
            "<li>Messages: {q_msgs}</li>"
            "<li>Agents: {q_agents}</li>"
            "<li>Training: {q_train} MB</li>"
            "</ul>"
            "<h3>Overage</h3>"
            "<ul>"
            "<li>Voice/min (pence): {ov_voice}</li>"
            "<li>Message (pence): {ov_msg}</li>"
            "</ul>"
            "<p>Thanks for choosing {site_name}!</p>"
        ),
    },
    "updated": {
        "subject": "{site_name}: Subscription updated",
        "text": (
            "Hello {user_display},\n\n"
            "Your subscription was updated.\n\n"
            "Plan: {package_name} ({billing_cycle})\n"
            "Price locked: {price_locked}\n"
            "Current period end: {cpe}\n\n"
            "Thank you!"
        ),
        "html": (
            "<p>Hello {user_display},</p>"
            "<p>Your subscription was updated.</p>"
            "<ul>"
            "<li><strong>Plan:</strong> {package_name} ({billing_cycle})</li>"
            "<li><strong>Price locked:</strong> {price_locked}</li>"
            "<li><strong>Current period end:</strong> {cpe}</li>"
            "</ul>"
            "<p>Thank you!</p>"
        ),
    },
    "renewed": {
        "subject": "{site_name}: Subscription renewed",
        "text": (
            "Hello {user_display},\n\n"
            "Your subscription has renewed.\n\n"
            "Plan: {package_name} ({billing_cycle})\n"
            "Price locked: {price_locked}\n"
            "New period end: {cpe}\n\n"
            "Thanks for staying with {site_name}!"
        ),
        "html": (
            "<p>Hello {user_display},</p>"
            "<p>Your subscription has renewed.</p>"
            "<ul>"
            "<li><strong>Plan:</strong> {package_name} ({billing_cycle})</li>"
            "<li><strong>Price locked:</strong> {price_locked}</li>"
            "<li><strong>New period end:</strong> {cpe}</li>"
            "</ul>"
            "<p>Thanks for staying with {site_name}!</p>"
        ),
    },
    "renewal_paid": {
        "subject": "{site_name}: Renewal payment successful",
        "text": (
            "Hello {user_display},\n\n"
            "Your renewal payment was successful.\n\n"
            "Plan: {package_name} ({billing_cycle})\n"
            "Price locked: {price_locked}\n"
            "New period end: {cpe}\n\n"
            "We appreciate your business!"
        ),
        "html": (
            "<p>Hello {user_display},</p>"
            "<p>Your renewal payment was successful.</p>"
            "<ul>"
            "<li><strong>Plan:</strong> {package_name} ({billing_cycle})</li>"
            "<li><strong>Price locked:</strong> {price_locked}</li>"
            "<li><strong>New period end:</strong> {cpe}</li>"
            "</ul>"
            "<p>We appreciate your business!</p>"
        ),
    },
    "cancelled": {
        "subject": "{site_name}: Subscription cancelled",
        "text": (
            "Hello {user_display},\n\n"
            "Your subscription has been cancelled.\n\n"
            "Plan: {package_name}\n"
            "Access ends: {cpe}\n\n"
            "We hope to see you again!"
        ),
        "html": (
            "<p>Hello {user_display},</p>"
            "<p>Your subscription has been cancelled.</p>"
            "<ul>"
            "<li><strong>Plan:</strong> {package_name}</li>"
            "<li><strong>Access ends:</strong> {cpe}</li>"
            "</ul>"
            "<p>We hope to see you again!</p>"
        ),
    },
    "deleted": {
        "subject": "{site_name}: Subscription deleted",
        "text": (
            "Hello {user_display},\n\n"
            "Your subscription has been permanently deleted.\n\n"
            "Plan: {package_name}\n\n"
            "If this was a mistake, contact support."
        ),
        "html": (
            "<p>Hello {user_display},</p>"
            "<p>Your subscription has been permanently deleted.</p>"
            "<p><strong>Plan:</strong> {package_name}</p>"
            "<p>If this was a mistake, contact support.</p>"
        ),
    },
    "expired": {
        "subject": "{site_name}: Subscription expired",
        "text": (
            "Hello {user_display},\n\n"
            "Your subscription has expired.\n\n"
            "Plan: {package_name}\n"
            "Expired on: {cpe}\n\n"
            "Please renew to continue enjoying premium features."
        ),
        "html": (
            "<p>Hello {user_display},</p>"
            "<p>Your subscription has expired.</p>"
            "<ul>"
            "<li><strong>Plan:</strong> {package_name}</li>"
            "<li><strong>Expired on:</strong> {cpe}</li>"
            "</ul>"
            "<p>Please renew to continue enjoying premium features.</p>"
        ),
    },
    "payment_failed": {
        "subject": "{site_name}: Payment failed",
        "text": (
            "Hello {user_display},\n\n"
            "We were unable to process your subscription payment.\n\n"
            "Plan: {package_name}\n\n"
            "Please update your payment method to avoid interruption."
        ),
        "html": (
            "<p>Hello {user_display},</p>"
            "<p>We were unable to process your subscription payment.</p>"
            "<p><strong>Plan:</strong> {package_name}</p>"
            "<p>Please update your payment method to avoid interruption.</p>"
        ),
    },
}


# =========================
# Mailer
# =========================

class SubscriptionMailer:
    """
    Fully self-contained email builder. No external templates.
    Usage:
        SubscriptionMailer(user).created(subscription)
        SubscriptionMailer(user).payment_failed(subscription)
        ...
    """

    def __init__(self, user):
        self.user = user
        self.from_email = _brand_from_email()
        self.to_email = user.email

    def _ctx(self, sub: Subscription) -> MailContext:
        pkg = sub.package
        quotas = (pkg.quotas or {})
        included = quotas.get("included", {}) or {}
        overage = quotas.get("overage", {}) or {}

        return MailContext(
            user_display=(self.user.get_full_name() or self.user.username or self.user.email),
            package_name=pkg.name,
            package_key=pkg.key,
            billing_cycle=sub.billing_cycle,
            price_locked_display=_fmt_money(sub.price_locked),
            current_period_start_display=_fmt_dt_iso(sub.current_period_start),
            current_period_end_display=_fmt_dt_iso(sub.current_period_end),
            stripe_subscription_id=sub.stripe_subscription_id,
            stripe_customer_id=sub.stripe_customer_id,
            stripe_price_id=sub.stripe_price_id,
            quotas=included,
            overage=overage,
            site_name=_site_name(),
        )

    def _render(self, event: str, ctx: MailContext) -> Tuple[str, str, Optional[str]]:
        tpl = TEMPLATES.get(event)
        if not tpl:
            # Safe fallback
            subject = f"{ctx.site_name}: Subscription notice"
            text = (
                f"Hello {ctx.user_display},\n\n"
                f"Plan: {ctx.package_name} ({ctx.billing_cycle})\n"
                f"Period: {ctx.current_period_start_display} → {ctx.current_period_end_display}\n"
            )
            return subject, text, None

        # Common substitutions
        subs = {
            "site_name": ctx.site_name,
            "user_display": ctx.user_display,
            "package_name": ctx.package_name,
            "billing_cycle": ctx.billing_cycle,
            "price_locked": ctx.price_locked_display,
            "cps": ctx.current_period_start_display,
            "cpe": ctx.current_period_end_display,
            "q_voice": ctx.quotas.get("voice_minutes", "—"),
            "q_msgs": ctx.quotas.get("messages", "—"),
            "q_agents": ctx.quotas.get("agents", "—"),
            "q_train": ctx.quotas.get("training_mb", "—"),
            "ov_voice": ctx.overage.get("voice_per_min_pence", "—"),
            "ov_msg": ctx.overage.get("msg_per_unit_pence", "—"),
        }

        subject = tpl["subject"].format(**subs)
        text = tpl["text"].format(**subs)
        html = tpl.get("html")
        html = html.format(**subs) if html else None
        return subject, text, html

    def _send(self, event: str, sub: Subscription, extra: Optional[Dict[str, Any]] = None) -> None:
        ctx = self._ctx(sub)
        subject, body_txt, body_html = self._render(event, ctx)

        email = EmailMultiAlternatives(subject, body_txt, self.from_email, [self.to_email])
        if body_html:
            email.attach_alternative(body_html, "text/html")
        email.send(fail_silently=False)

    # Public API (events)
    def created(self, sub: Subscription) -> None:        self._send("created", sub)
    def updated(self, sub: Subscription) -> None:        self._send("updated", sub)
    def renewed(self, sub: Subscription) -> None:        self._send("renewed", sub)
    def renewal_paid(self, sub: Subscription) -> None:   self._send("renewal_paid", sub)
    def cancelled(self, sub: Subscription) -> None:      self._send("cancelled", sub)
    def deleted(self, sub: Subscription) -> None:        self._send("deleted", sub)
    def expired(self, sub: Subscription) -> None:        self._send("expired", sub)
    def payment_failed(self, sub: Subscription) -> None: self._send("payment_failed", sub)
