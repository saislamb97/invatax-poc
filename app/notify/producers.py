# notify/producers.py
from __future__ import annotations
import json
from django.conf import settings
from django_kafka.producer import Producer
from .topics import NotifyEventsTopic

producer = Producer()

def emit(*, user_id: int, event: str, title: str, body: str = "", level: str = "info",
         channels: list[str] | None = None, data: dict | None = None):
    """
    Publish a notification intent to Kafka.
    """
    payload = {
        "event": event, "user_id": int(user_id),
        "title": title, "body": body, "level": level,
        "channels": channels or ["dashboard"],
        "data": data or {},
    }
    # Key by user for per-user ordering if you need it later
    key = f"user:{user_id}"
    NotifyEventsTopic().produce(key=key, value=json.dumps(payload))
