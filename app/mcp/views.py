from __future__ import annotations

import json
import logging
from typing import Any, Dict

from asgiref.sync import sync_to_async
from django.http import JsonResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt

from .models import (
    WhatsAppEndpoint,
    MessengerEndpoint,
    InstagramEndpoint,
    TelegramEndpoint,
    MessageLog,
)
from security.decorators.billing import (
    require_subscription,
    require_package,
    require_billing_cycle,
    require_active_or_grace,
    require_quota,
)
from billing.models import Package

log = logging.getLogger(__name__)


def _verify_meta(mode: str | None, token: str | None, challenge: str | None, expected_token: str) -> HttpResponse:
    if mode == "subscribe" and token and token == expected_token:
        return HttpResponse(challenge or "", content_type="text/plain", status=200)
    return HttpResponse("Forbidden", content_type="text/plain", status=403)


# ========== WhatsApp ==========
@csrf_exempt
async def whatsapp_webhook(request, bot_id: str):
    endpoint = await sync_to_async(get_object_or_404)(WhatsAppEndpoint, agent__bot_id=bot_id, is_active=True)

    if request.method == "GET":
        return _verify_meta(
            request.GET.get("hub.mode"),
            request.GET.get("hub.verify_token"),
            request.GET.get("hub.challenge"),
            endpoint.meta_verify_token,
        )

    body = json.loads(request.body or "{}")
    try:
        value = (body.get("entry") or [{}])[0].get("changes", [{}])[0].get("value", {})
        msgs = value.get("messages") or []
        contacts = value.get("contacts") or [{}]
        wa_id = (contacts[0] or {}).get("wa_id", "")
        for msg in msgs:
            text = (msg.get("text") or {}).get("body") or ""
            MessageLog.objects.create(
                user=endpoint.user,
                agent=endpoint.agent,
                service="whatsapp",
                bot_id=str(endpoint.agent.bot_id),
                direction="in",
                external_id=str(msg.get("id", "")),
                sender=str(wa_id),
                recipient="bot",
                text=text,
                payload=body,
            )
    except Exception as e:
        log.exception("WA webhook parse error: %s", e)
        return JsonResponse({"status": "error", "detail": "parse_error"}, status=200)

    return JsonResponse({"status": "ok"}, status=200)


# ========== Messenger ==========
@csrf_exempt
async def messenger_webhook(request, bot_id: str):
    endpoint = await sync_to_async(get_object_or_404)(MessengerEndpoint, agent__bot_id=bot_id, is_active=True)

    if request.method == "GET":
        return _verify_meta(
            request.GET.get("hub.mode"),
            request.GET.get("hub.verify_token"),
            request.GET.get("hub.challenge"),
            endpoint.meta_verify_token,
        )

    body = json.loads(request.body or "{}")
    try:
        value = (body.get("entry") or [{}])[0].get("changes", [{}])[0].get("value", {})
        msgs = value.get("messages") or []
        for msg in msgs:
            from_id = (msg.get("from") or {}).get("id", "")
            text = msg.get("text") or ""
            MessageLog.objects.create(
                user=endpoint.user,
                agent=endpoint.agent,
                service="messenger",
                bot_id=str(endpoint.agent.bot_id),
                direction="in",
                external_id=str(msg.get("id", "")),
                sender=str(from_id),
                recipient="bot",
                text=text,
                payload=body,
            )
    except Exception as e:
        log.exception("Messenger webhook parse error: %s", e)
        return JsonResponse({"status": "error", "detail": "parse_error"}, status=200)

    return JsonResponse({"status": "ok"}, status=200)


# ========== Instagram ==========
@csrf_exempt
async def instagram_webhook(request, bot_id: str):
    endpoint = await sync_to_async(get_object_or_404)(InstagramEndpoint, agent__bot_id=bot_id, is_active=True)

    if request.method == "GET":
        return _verify_meta(
            request.GET.get("hub.mode"),
            request.GET.get("hub.verify_token"),
            request.GET.get("hub.challenge"),
            endpoint.meta_verify_token,
        )

    body = json.loads(request.body or "{}")
    try:
        value = (body.get("entry") or [{}])[0].get("changes", [{}])[0].get("value", {})
        msgs = value.get("messages") or []
        for msg in msgs:
            from_id = (msg.get("from") or {}).get("id", "")
            text = msg.get("text") or ""
            MessageLog.objects.create(
                user=endpoint.user,
                agent=endpoint.agent,
                service="instagram",
                bot_id=str(endpoint.agent.bot_id),
                direction="in",
                external_id=str(msg.get("id", "")),
                sender=str(from_id),
                recipient="bot",
                text=text,
                payload=body,
            )
    except Exception as e:
        log.exception("Instagram webhook parse error: %s", e)
        return JsonResponse({"status": "error", "detail": "parse_error"}, status=200)

    return JsonResponse({"status": "ok"}, status=200)


# ========== Telegram ==========
@csrf_exempt
async def telegram_webhook(request, bot_id: str):
    endpoint = await sync_to_async(get_object_or_404)(TelegramEndpoint, agent__bot_id=bot_id, is_active=True)

    body = json.loads(request.body or "{}")
    try:
        message = body.get("message") or body.get("edited_message")
        if not message:
            return JsonResponse({"status": "ignored"}, status=200)
        chat = message.get("chat", {}) or {}
        from_id = chat.get("id", "")
        text = message.get("text") or ""
        MessageLog.objects.create(
            user=endpoint.user,
            agent=endpoint.agent,
            service="telegram",
            bot_id=str(endpoint.agent.bot_id),
            direction="in",
            external_id=str(message.get("message_id", "")),
            sender=str(from_id),
            recipient="bot",
            text=text,
            payload=body,
        )
    except Exception as e:
        log.exception("Telegram webhook parse error: %s", e)
        return JsonResponse({"status": "error", "detail": "parse_error"}, status=200)

    return JsonResponse({"status": "ok"}, status=200)
