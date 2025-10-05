# api/consumers/notify.py

import logging
from typing import Any

from django.conf import settings
from django_kafka import kafka
from django_kafka.consumer import Consumer, Topics
from notify.topics import NotifyEventsTopic

from channels.generic.websocket import AsyncJsonWebsocketConsumer

logger = logging.getLogger(__name__)


# ---- Kafka Consumer Setup (django-kafka) ----
@kafka.consumers()
class NotifyConsumer(Consumer):
    """
    Kafka consumer that listens to notification events and triggers
    WebSocket fan-out + DB/email processing via topic.consume().
    """
    topics = Topics(NotifyEventsTopic())
    config = {
        "group.id": "teamai-notify",
        "auto.offset.reset": "latest",
        "enable.auto.offset.store": False,
    }

    def on_message(self, msg, *args, **kwargs):
        """
        Optional hook: log every raw Kafka message before .consume() runs.
        """
        try:
            logger.debug(
                "NotifyConsumer received message: topic=%s partition=%s offset=%s key=%s value=%s headers=%s",
                msg.topic(),
                msg.partition(),
                msg.offset(),
                msg.key(),
                msg.value(),
                msg.headers(),
            )
        except Exception:
            logger.exception("Error logging Kafka message metadata")
        # fall back to parent handler
        return super().on_message(msg, *args, **kwargs)


# ---- WebSocket Consumer Setup (Django Channels) ----
class NotificationConsumer(AsyncJsonWebsocketConsumer):
    """
    WebSocket consumer for pushing live notifications to authenticated users.
    """

    async def connect(self) -> None:
        user = self.scope.get("user")
        logger.debug("NotificationConsumer.connect called for user=%s", getattr(user, "id", None))

        if not getattr(user, "is_authenticated", False):
            logger.warning("Unauthenticated WebSocket attempt (closing)")
            await self.close(code=4401)
            return

        group_prefix = getattr(settings, "NOTIFY_GROUP_PREFIX", "notify_user_")
        self.group = f"{group_prefix}{user.id}"

        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()
        await self.send_json({"type": "notify_connected"})
        logger.info("WebSocket connected: user=%s group=%s", user.id, self.group)

    async def disconnect(self, code: int) -> None:
        logger.debug("NotificationConsumer.disconnect called (code=%s)", code)
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)
            logger.info("WebSocket disconnected: group=%s", self.group)

    async def notify_event(self, event: dict[str, Any]) -> None:
        """
        Handler for fanout messages sent from Kafka consumer via Channels group.
        """
        logger.debug("notify_event received: %s", event)

        payload = event.get("event", {})
        if not isinstance(payload, dict):
            logger.warning("Invalid notify_event payload (expected dict): %s", payload)
            return

        await self.send_json(payload)
        logger.info("Notification pushed via WebSocket: user_group=%s payload=%s", getattr(self, "group", "?"), payload)
