# mcp/tools/agent.py
from __future__ import annotations

import logging, math, time
from typing import Any, Dict, List, Optional
from asgiref.sync import sync_to_async
from langchain_core.tools import tool
import wikipedia
from wikipedia.exceptions import PageError, DisambiguationError

from django.core.exceptions import ObjectDoesNotExist

# MCP imports
from mcp.models import (
    WhatsAppEndpoint,
    MessengerEndpoint,
    InstagramEndpoint,
    TelegramEndpoint,
    CalendarCredential,
)
from mcp.channels import ChannelRouter
from mcp.calendars import GoogleCalendarClient, MicrosoftCalendarClient, AppleCalendarICS

logger = logging.getLogger(__name__)

# -----------------------------
# helpers
# -----------------------------
def _mask(s: Optional[str], keep: int = 4) -> str:
    if not s:
        return ""
    return s[:keep] + "…" if len(s) > keep else s

async def _get_endpoint_async(service: str, bot_id: str):
    """
    Resolve and return an active MCP messaging endpoint object for the given service and agent.bot_id.
    Raises:
        ValueError if the service is unsupported or no active endpoint is found.
    """
    t0 = time.monotonic()
    service_l = (service or "").lower()
    model_map = {
        "whatsapp":  WhatsAppEndpoint,
        "messenger": MessengerEndpoint,
        "instagram": InstagramEndpoint,
        "telegram":  TelegramEndpoint,
    }
    Model = model_map.get(service_l)
    if not Model:
        logger.warning("[mcp:endpoint] unsupported service=%r bot_id=%s", service, _mask(bot_id))
        raise ValueError(f"Unsupported service '{service}'")

    try:
        obj = await sync_to_async(Model.objects.get)(agent__bot_id=bot_id, is_active=True)
        logger.info("[mcp:endpoint] resolved service=%s bot_id=%s id=%s in %.1fms",
                    service_l, _mask(bot_id), getattr(obj, "id", None),
                    (time.monotonic() - t0) * 1000)
        return obj
    except ObjectDoesNotExist:
        logger.error("[mcp:endpoint] no active endpoint service=%s bot_id=%s", service_l, _mask(bot_id))
        raise ValueError(f"No active {service_l} endpoint found for bot_id='{bot_id}'")
    except Exception:
        logger.exception("[mcp:endpoint] lookup failed service=%s bot_id=%s", service_l, _mask(bot_id))
        raise

async def _pick_calendar_credential_async(
    user_id: int, agent_id: int, provider: str, account_email: Optional[str]
) -> CalendarCredential:
    """
    Pick an active CalendarCredential for (user_id, agent_id, provider[, account_email]).
    Raises:
        ValueError if none found.
    """
    t0 = time.monotonic()
    qs = CalendarCredential.objects.filter(user_id=user_id, agent_id=agent_id, provider=provider, is_active=True)
    if account_email:
        qs = qs.filter(account_email=account_email)
    cred = await sync_to_async(qs.first)()
    if not cred:
        logger.error("[mcp:cal] no credential user=%s agent=%s provider=%s acct=%s",
                     user_id, agent_id, provider, account_email or "")
        raise ValueError("No active CalendarCredential found for given parameters.")
    logger.info("[mcp:cal] credential user=%s agent=%s provider=%s acct=%s id=%s in %.1fms",
                user_id, agent_id, provider, account_email or "", getattr(cred, "id", None),
                (time.monotonic() - t0) * 1000)
    return cred

def _calendar_client(cred: CalendarCredential):
    """
    Return a concrete calendar client instance for the given credential provider.
    Supported: google | microsoft | apple_ics
    """
    p = cred.provider
    if p == "google":    return GoogleCalendarClient(cred)
    if p == "microsoft": return MicrosoftCalendarClient(cred)
    if p == "apple_ics": return AppleCalendarICS(cred)
    raise ValueError(f"Unsupported calendar provider '{p}'")

# -----------------------------
# tools
# -----------------------------
@tool
async def search_wikipedia(query: str) -> str:
    """
    Look up a topic on Wikipedia and return a brief 1–2 sentence summary.

    Args:
        query: The topic or page title to summarize (e.g., "Alan Turing").

    Returns:
        A short English summary string if found.
        If the query is ambiguous, returns a hint with up to 5 options.
        If not found or on error, returns a readable error message string.
    """
    t0 = time.monotonic()
    try:
        logger.info("[tool:wikipedia] query=%r", query)
        summary = await sync_to_async(wikipedia.summary)(query, sentences=2)
        logger.debug("[tool:wikipedia] ok len=%d in %.1fms", len(summary or ""), (time.monotonic() - t0) * 1000)
        return summary
    except DisambiguationError as e:
        opts = ", ".join(e.options[:5])
        logger.warning("[tool:wikipedia] disambiguation query=%r opts=%s", query, opts)
        return f"'{query}' is ambiguous. Try one of: {opts}"
    except PageError:
        logger.info("[tool:wikipedia] not_found query=%r", query)
        return f"No Wikipedia page found for '{query}'."
    except Exception as e:
        logger.exception("[tool:wikipedia] error query=%r", query)
        return f"Wikipedia Error: {e}"

@tool
async def calculate_math_expression(expression: str) -> str:
    """
    Evaluate a basic math expression and return the numeric result as a string.

    Supported:
        +, -, *, /, **, %, parentheses; and sqrt() via a safe locals mapping.

    Args:
        expression: A small arithmetic expression (e.g., "2*(3+4) - sqrt(9)").

    Returns:
        The computed result as a string (e.g., "11.0") or an error string on failure.

    Notes:
        - Execution is sandboxed with no builtins exposed except sqrt.
        - This is for simple arithmetic only; no variables or advanced functions.
    """
    t0 = time.monotonic()
    try:
        logger.info("[tool:calc] expr=%r", expression)
        res = await sync_to_async(eval, thread_sensitive=True)(
            expression, {"__builtins__": {}}, {"sqrt": math.sqrt}
        )
        logger.debug("[tool:calc] ok result=%s in %.1fms", res, (time.monotonic() - t0) * 1000)
        return str(res)
    except Exception as e:
        logger.exception("[tool:calc] error expr=%r", expression)
        return f"Math Error: {e}"

@tool
async def send_message(service: str, bot_id: str, recipient: str, text: str) -> Dict[str, Any]:
    """
    Send a plain-text message through a connected messaging channel.

    Channels:
        whatsapp | messenger | instagram | telegram

    Args:
        service: Target channel name (case-insensitive).
        bot_id: The agent's bot UUID (must have an active endpoint for the service).
        recipient: Channel-specific recipient identifier (e.g., phone/user id).
        text: Message body (1..4000 chars).

    Returns:
        Provider response payload (dict) on success.
        Raises ValueError if the service is unsupported or endpoint missing.

    Behavior:
        - Does not claim success unless the provider call returns without error.
        - Logs masked identifiers for safety.
    """
    if not text or len(text) > 4000:
        raise ValueError("text must be 1..4000 chars")
    t0 = time.monotonic()
    endpoint = await _get_endpoint_async(service, bot_id)
    router = ChannelRouter(endpoint)
    resp = await router.send_text(recipient, text)
    logger.debug("[mcp:send] ok in %.1fms", (time.monotonic() - t0) * 1000)
    return resp

@tool
async def create_calendar_event(
    user_id: int,
    agent_id: int,
    provider: str,
    summary: str,
    start_utc: str,
    end_utc: str,
    account_email: Optional[str] = None,
    description: Optional[str] = "",
    location: Optional[str] = "",
    attendees: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Create a calendar event with the tenant's connected provider.

    Providers:
        google | microsoft | apple_ics

    Args:
        user_id: Tenant/user id (for credential lookup).
        agent_id: Agent id (for per-agent credential scoping).
        provider: Calendar provider key.
        summary: Event title.
        start_utc: ISO8601 start in UTC (e.g., "2025-09-01T08:00:00Z").
        end_utc: ISO8601 end in UTC.
        account_email: Optional specific account to target (if multiple).
        description: Optional description.
        location: Optional location string.
        attendees: Optional list of attendee emails.

    Returns:
        Provider event payload (dict) on success.

    Raises:
        ValueError if required fields missing or no active credential is found.

    Notes:
        - For apple_ics, implementation may generate/send an ICS instead of a direct API create.
        - The calling agent should NOT claim success unless this tool returns a non-error payload.
    """
    attendees = attendees or []
    if not summary or not start_utc or not end_utc:
        raise ValueError("summary, start_utc, end_utc are required")
    cred = await _pick_calendar_credential_async(user_id, agent_id, provider, account_email)
    client = _calendar_client(cred)
    return await client.create_event({
        "user_id": user_id,
        "agent_id": agent_id,
        "provider": provider,
        "account_email": account_email,
        "summary": summary,
        "start_utc": start_utc,
        "end_utc": end_utc,
        "description": description or "",
        "location": location or "",
        "attendees": attendees,
    })

@tool
async def update_calendar_event(
    user_id: int,
    agent_id: int,
    provider: str,
    event_id: str,
    account_email: Optional[str] = None,
    summary: Optional[str] = None,
    start_utc: Optional[str] = None,
    end_utc: Optional[str] = None,
    description: Optional[str] = None,
    location: Optional[str] = None,
    attendees: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Update an existing calendar event with the tenant's connected provider.

    Providers:
        google | microsoft | apple_ics

    Args:
        user_id: Tenant/user id (for credential lookup).
        agent_id: Agent id (for per-agent credential scoping).
        provider: Calendar provider key.
        event_id: Provider-specific event ID to update.
        account_email: Optional account selector.
        summary/start_utc/end_utc/description/location/attendees: Only provided fields are updated.

    Returns:
        Provider response payload (dict) on success.

    Raises:
        ValueError if credential not found or provider unsupported.

    Notes:
        - The agent should report failure to the user if this tool errors (do not claim success).
    """
    cred = await _pick_calendar_credential_async(user_id, agent_id, provider, account_email)
    client = _calendar_client(cred)
    patch = {
        k: v
        for k, v in dict(
            summary=summary,
            start_utc=start_utc,
            end_utc=end_utc,
            description=description,
            location=location,
            attendees=attendees,
        ).items()
        if v is not None
    }
    return await client.update_event(event_id, patch)

# -----------------------------
# Canonical registry (align with Agent.tools choices)
# -----------------------------
AGENT_TOOLS: Dict[str, Any] = {
    "search_wikipedia": search_wikipedia,
    "calculate_math_expression": calculate_math_expression,
    "send_message": send_message,
    "create_calendar_event": create_calendar_event,
    "update_calendar_event": update_calendar_event,
}
