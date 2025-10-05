# notify/email.py
from __future__ import annotations

import logging
from email.utils import formataddr
from typing import Optional

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.template import TemplateDoesNotExist

from .models import Notification, NotificationPreference

logger = logging.getLogger(__name__)

# ---- knobs you can tweak without touching call sites ----
USE_CELERY = False  # flip to True if you wire the optional Celery task at the bottom


def _pref_allows_email(n: Notification) -> bool:
    """
    Per-user switchboard:
      - exact key match (e.g., "billing.payment_succeeded")
      - otherwise default to "channels" field on the Notification
    """
    pref = NotificationPreference.objects.filter(user_id=n.user_id, key=n.key).first()
    if pref is not None:
        return bool(pref.email_enabled)
    return "email" in (n.channels or [])


def _recipient(n: Notification) -> Optional[str]:
    """
    Returns a properly formatted recipient or None.
    """
    user = getattr(n, "user", None)
    if not user:
        return None
    email = getattr(user, "email", "") or ""
    email = email.strip()
    if not email:
        return None

    # Friendly display name if present
    display_name = getattr(user, "username", "") or getattr(user, "email", "")
    try:
        return formataddr((display_name, email))
    except Exception:
        return email  # fall back to bare email


def _from_address() -> str:
    """
    Use DEFAULT_FROM_EMAIL from settings with BRAND_NAME as display name when possible.
    """
    sender = getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@localhost").strip()
    brand = getattr(settings, "BRAND_NAME", None) or getattr(settings, "BRAND_SHORT", None) or "Team AI"
    try:
        return formataddr((brand, sender))
    except Exception:
        return sender


def _headers(n: Notification) -> dict:
    """
    Nice-to-have headers for better deliverability and user experience.
    """
    headers = {}
    # List-Unsubscribe (mailto and/or URL)
    deep = (n.data or {}).get("deep_link") or "/"
    public_base = getattr(settings, "PUBLIC_BASE_URL", "/")
    try:
        url = f"{public_base.rstrip('/')}/account/notifications"  # adjust to your preferences page if different
    except Exception:
        url = deep

    headers["List-Unsubscribe"] = f"<{url}>"
    headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    return headers


def maybe_send_email(n: Notification) -> bool:
    """
    Conditionally send an email for a notification.
    Returns True if an email was (attempted to be) sent, False otherwise.
    """
    if not _pref_allows_email(n):
        logger.debug("Email suppressed by preference or channels: key=%s user=%s", n.key, n.user_id)
        return False

    to_addr = _recipient(n)
    if not to_addr:
        logger.info("No recipient email for user=%s; skip email for key=%s", n.user_id, n.key)
        return False

    if USE_CELERY:
        try:
            # Hand off to Celery (task defined below). Safe to call even if Celery not running—just logs enqueue failure.
            send_notification_email.delay(n.id)
            return True
        except Exception:
            logger.exception("Failed to enqueue notification email; falling back to inline send")

    return _send_inline(n, to_addr)


def _render_html(n: Notification) -> str:
    """
    Render HTML with graceful fallback when the template is missing.
    """
    try:
        return render_to_string("notification.html", {"n": n})
    except TemplateDoesNotExist:
        # Fallback minimal HTML
        body = (n.body or n.title or "").replace("\n", "<br/>")
        return f"""<!doctype html><html><body>
            <h3>{n.title}</h3>
            <p>{body}</p>
        </body></html>"""


def _send_inline(n: Notification, to_addr: str) -> bool:
    """
    Synchronously send the email using Django's email backend.
    """
    subject = n.title or (n.key or "Notification")
    text_body = n.body or n.title or "You have a new notification."
    html_body = _render_html(n)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=_from_address(),
        to=[to_addr],
        reply_to=[_from_address()],  # reuse brand sender as reply-to (adjust if you have a support mailbox)
        headers=_headers(n),
        connection=get_connection(),  # uses EMAIL_* settings from settings.py
    )
    msg.attach_alternative(html_body, "text/html")

    try:
        sent = msg.send(fail_silently=bool(getattr(settings, "DEBUG", False)))
        if sent:
            logger.debug("Notification email sent: key=%s user=%s", n.key, n.user_id)
            return True
        logger.warning("Notification email NOT sent (backend returned 0): key=%s user=%s", n.key, n.user_id)
        return False
    except Exception:
        logger.exception("Notification email send failed: key=%s user=%s", n.key, n.user_id)
        return False


# ---- Optional Celery task (enable by setting USE_CELERY=True above) ----
try:
    from celery import shared_task

    @shared_task(bind=True, max_retries=2, acks_late=True)
    def send_notification_email(self, notification_id: int) -> bool:
        from .models import Notification  # local import to avoid celery import cycles
        n = Notification.objects.filter(pk=notification_id).select_related("user").first()
        if not n:
            logger.warning("send_notification_email: notification missing id=%s", notification_id)
            return False
        to_addr = _recipient(n)
        if not to_addr:
            logger.info("send_notification_email: no recipient for id=%s user=%s", notification_id, getattr(n, "user_id", None))
            return False
        return _send_inline(n, to_addr)
except Exception:
    # Celery not installed/loaded—safe to ignore.
    pass
