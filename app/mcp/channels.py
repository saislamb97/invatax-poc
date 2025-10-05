from __future__ import annotations
import json
import logging
from typing import Any, Dict, Union

import aiohttp

from mcp.models import (
    WhatsAppEndpoint,
    MessengerEndpoint,
    InstagramEndpoint,
    TelegramEndpoint,
    MessageLog,
)

log = logging.getLogger(__name__)
if not log.handlers:
    logging.basicConfig(level=logging.INFO)


Endpoint = Union[WhatsAppEndpoint, MessengerEndpoint, InstagramEndpoint, TelegramEndpoint]


class ChannelRouter:
    """Unified interface for sending text across WA / Messenger / IG / Telegram."""
    def __init__(self, endpoint: Endpoint):
        self.endpoint = endpoint
        self.service = getattr(endpoint, "_webhook_slug", "").lower()
        if self.service not in {"whatsapp", "messenger", "instagram", "telegram"}:
            raise ValueError(f"Unsupported endpoint type: {type(endpoint).__name__}")

    async def send_text(self, recipient_id: str, text: str) -> Dict[str, Any]:
        if self.service == "whatsapp":
            return await self._send_whatsapp(recipient_id, text)
        if self.service == "messenger":
            return await self._send_messenger(recipient_id, text)
        if self.service == "instagram":
            return await self._send_instagram(recipient_id, text)
        if self.service == "telegram":
            return await self._send_telegram(recipient_id, text)
        raise ValueError(f"Unsupported service: {self.service}")

    # ----- Providers -----

    async def _send_whatsapp(self, recipient: str, text: str) -> Dict[str, Any]:
        url = f"https://graph.facebook.com/{self.endpoint.meta_api_version}/{self.endpoint.meta_phone_id}/messages"
        headers = {
            "Authorization": f"Bearer {self.endpoint.meta_access_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "messaging_product": "whatsapp",
            "to": recipient,
            "type": "text",
            "text": {"preview_url": False, "body": text},
        }
        return await self._post_and_log(url, headers, payload, recipient, text)

    async def _send_messenger(self, recipient: str, text: str) -> Dict[str, Any]:
        url = f"https://graph.facebook.com/{self.endpoint.meta_api_version}/me/messages"
        headers = {
            "Authorization": f"Bearer {self.endpoint.meta_access_token}",
            "Content-Type": "application/json",
        }
        payload = {"recipient": {"id": recipient}, "message": {"text": text}}
        return await self._post_and_log(url, headers, payload, recipient, text)

    async def _send_instagram(self, recipient: str, text: str) -> Dict[str, Any]:
        # For IG messaging via Graph, /me/messages is used with an IG-enabled page access token
        url = f"https://graph.facebook.com/{self.endpoint.meta_api_version}/me/messages"
        headers = {
            "Authorization": f"Bearer {self.endpoint.meta_access_token}",
            "Content-Type": "application/json",
        }
        payload = {"messaging_type": "RESPONSE", "recipient": {"id": recipient}, "message": {"text": text}}
        return await self._post_and_log(url, headers, payload, recipient, text)

    async def _send_telegram(self, recipient: str, text: str) -> Dict[str, Any]:
        token = self.endpoint.telegram_bot_token
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        headers = {"Content-Type": "application/json"}
        payload = {"chat_id": recipient, "text": text}
        return await self._post_and_log(url, headers, payload, recipient, text)

    # ----- Helpers -----

    async def _post_and_log(
        self,
        url: str,
        headers: Dict[str, str],
        payload: Dict[str, Any],
        recipient: str,
        text: str,
    ) -> Dict[str, Any]:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, headers=headers, json=payload) as res:
                body = await res.text()
                ok = res.status in (200, 201)
                try:
                    data = json.loads(body)
                except Exception:
                    data = {"raw": body}

                MessageLog.objects.create(
                    user=self.endpoint.user,
                    agent=self.endpoint.agent,
                    service=self.service,
                    bot_id=str(self.endpoint.agent.bot_id),
                    direction="out",
                    external_id=str(data.get("id", "")),
                    sender="mcp",
                    recipient=recipient,
                    text=text,
                    payload={"request": payload, "response": data, "status": res.status},
                )

                if not ok:
                    raise RuntimeError(f"{self.service} error {res.status}: {body}")
                return data
