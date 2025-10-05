from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from asgiref.sync import async_to_sync
from confluent_kafka.serialization import MessageField
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django_kafka.topic import Topic

from .models import Notification, NotificationPreference

logger = logging.getLogger(__name__)


# --- Utility helpers ---

def _json_load(x: bytes | str | None) -> Dict[str, Any]:
    if x is None:
        return {}
    if isinstance(x, (bytes, bytearray)):
        try:
            x = x.decode("utf-8", "ignore")
        except Exception:
            return {}
    try:
        val = json.loads(x)
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}

def _norm_channels(channels: Any) -> list[str]:
    if not channels:
        return ["dashboard"]
    if isinstance(channels, (list, tuple)):
        return [str(c).strip().lower() for c in channels if str(c).strip().lower() in {"dashboard", "email"}] or ["dashboard"]
    try:
        return _norm_channels(str(channels).split(","))
    except Exception:
        return ["dashboard"]

def _header_str(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        try:
            return v.decode("utf-8", "ignore")
        except Exception:
            return None
    return str(v)

def _recipient_allows_email(user_id: int, key: str, default_channels: list[str]) -> bool:
    pref = NotificationPreference.objects.filter(user_id=user_id, key=key).first()
    if pref:
        return pref.email_enabled
    return "email" in default_channels


# --- Kafka Topic Consumer ---

class NotifyEventsTopic(Topic):
    name = getattr(settings, "NOTIFY_TOPIC", "notify.events.v1")

    def consume(self, msg):
        headers = {k: _header_str(v) for k, v in (msg.headers() or [])}
        payload = _json_load(self.deserialize(msg.value(), MessageField.VALUE, msg.headers()))

        user_id = int(payload.get("user_id") or 0)
        if not user_id:
            logger.warning("notify: missing user_id; skipping message")
            return

        key = (payload.get("event") or "misc.event").strip()
        title = (payload.get("title") or key).strip()
        body = (payload.get("body") or "").strip()
        level = (payload.get("level") or "info").strip().lower()
        if level not in {"info", "warning", "error", "success"}:
            level = "info"
        channels = _norm_channels(payload.get("channels"))
        data = payload.get("data") or {}

        event_id = (payload.get("event_id") or headers.get("event_id") or headers.get("ce-id") or "").strip()
        dedupe_key = (payload.get("dedupe_key") or "").strip()

        # Store to DB
        with transaction.atomic():
            n = None
            if event_id:
                n = Notification.objects.filter(user_id=user_id, key=key, data__event_id=event_id).first()
            elif dedupe_key:
                n = Notification.objects.filter(user_id=user_id, key=key, data__dedupe_key=dedupe_key).first()

            if not n:
                if event_id:
                    data["event_id"] = event_id
                if dedupe_key:
                    data["dedupe_key"] = dedupe_key
                n = Notification.objects.create(
                    user_id=user_id,
                    key=key,
                    title=title,
                    body=body,
                    data=data,
                    level=level,
                    channels=channels,
                )

        # WebSocket push
        try:
            from channels.layers import get_channel_layer
            group = f"{getattr(settings, 'NOTIFY_GROUP_PREFIX', 'notify_user_')}{user_id}"
            async_to_sync(get_channel_layer().group_send)(
                group,
                {
                    "type": "notify.event",
                    "event": {
                        "id": n.id,
                        "key": n.key,
                        "title": n.title,
                        "body": n.body,
                        "level": n.level,
                        "data": n.data,
                        "created_at": timezone.localtime(n.created_at).isoformat(),
                    },
                },
            )
        except Exception:
            logger.exception("notify: WebSocket push failed. user_id=%s key=%s", user_id, key)

        # Email
        try:
            if _recipient_allows_email(user_id, key, channels):
                from .email import maybe_send_email
                maybe_send_email(n)
        except Exception:
            logger.exception("notify: email send failed. user_id=%s key=%s", user_id, key)

        logger.debug(
            "notify: delivered user_id=%s key=%s event_id=%s dedupe=%s channels=%s",
            user_id, key, event_id or "-", dedupe_key or "-", channels,
        )


# --- Kafka Producer ---

def publish_notification(
    *,
    user_id: int,
    event: str,
    title: str | None = None,
    body: str | None = None,
    level: str = "info",
    channels: list[str] | None = None,
    data: Dict[str, Any] | None = None,
    event_id: str | None = None,
    dedupe_key: str | None = None,
    key: str | None = None,
) -> None:
    payload: Dict[str, Any] = {
        "event": event,
        "user_id": int(user_id),
        "title": title,
        "body": body,
        "level": level,
        "channels": channels or ["dashboard"],
        "data": data or {},
    }
    if event_id:
        payload["event_id"] = event_id
    if dedupe_key:
        payload["dedupe_key"] = dedupe_key

    msg_key = str(key if key is not None else user_id)

    try:
        NotifyEventsTopic().produce(key=msg_key, value=json.dumps(payload))
    except Exception:
        logger.exception("notify: Kafka produce failed. user_id=%s event=%s", user_id, event)
