from __future__ import annotations
import logging
from typing import Dict, Any, Optional, List

import aiohttp
from django.core.mail import EmailMessage
from django.utils.timezone import now

from mcp.models import CalendarCredential, EventLog, EmailCredential

log = logging.getLogger(__name__)
if not log.handlers:
    logging.basicConfig(level=logging.INFO)


# ------------------------
# Utilities
# ------------------------

def _calendar_id(cred: CalendarCredential) -> str:
    # Google: 'primary' if blank; Microsoft: blank means default (Graph uses /me/events)
    if cred.provider == "google":
        return cred.default_calendar_id or "primary"
    return cred.default_calendar_id  # may be empty for Graph /me/events

def _attendees_list(attendees: List[str]) -> List[str]:
    return [a for a in attendees or [] if a]

def _tz_or_utc(cred: CalendarCredential) -> str:
    return cred.timezone or "UTC"


# ------------------------
# Google Calendar
# ------------------------

class GoogleCalendarClient:
    def __init__(self, cred: CalendarCredential):
        self.cred = cred

    async def create_event(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        cal_id = _calendar_id(self.cred)
        url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events"
        headers = {"Authorization": f"Bearer {self.cred.access_token}", "Content-Type": "application/json"}
        body = {
            "summary": payload["summary"],
            "description": payload.get("description", ""),
            "start": {"dateTime": payload["start_utc"], "timeZone": "UTC"},
            "end": {"dateTime": payload["end_utc"], "timeZone": "UTC"},
            "attendees": [{"email": e} for e in _attendees_list(payload.get("attendees", []))],
            "location": payload.get("location", ""),
        }
        if self.cred.send_updates if hasattr(self.cred, "send_updates") else True:
            body["guestsCanInviteOthers"] = True

        async with aiohttp.ClientSession() as session:
            async with session.post(url, headers=headers, json=body) as res:
                data = await res.json()
                if res.status not in (200, 201):
                    raise RuntimeError(f"Google Calendar error {res.status}: {data}")
                EventLog.objects.create(
                    user=self.cred.user, agent=self.cred.agent, credential=self.cred, operation="create",
                    external_event_id=data.get("id",""), summary=payload["summary"],
                    description=payload.get("description",""), location=payload.get("location",""),
                    start_utc=payload["start_utc"], end_utc=payload["end_utc"],
                    timezone="UTC", attendees=_attendees_list(payload.get("attendees", [])),
                    payload=data,
                )
                return data

    async def update_event(self, event_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        cal_id = _calendar_id(self.cred)
        url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events/{event_id}"
        headers = {"Authorization": f"Bearer {self.cred.access_token}", "Content-Type": "application/json"}
        body = {
            "summary": payload.get("summary"),
            "description": payload.get("description"),
            "start": {"dateTime": payload.get("start_utc"), "timeZone": "UTC"} if payload.get("start_utc") else None,
            "end": {"dateTime": payload.get("end_utc"), "timeZone": "UTC"} if payload.get("end_utc") else None,
            "attendees": [{"email": e} for e in _attendees_list(payload.get("attendees", []))] if payload.get("attendees") else None,
            "location": payload.get("location"),
        }
        body = {k: v for k, v in body.items() if v is not None}

        async with aiohttp.ClientSession() as session:
            async with session.patch(url, headers=headers, json=body) as res:
                data = await res.json()
                if res.status not in (200, 201):
                    raise RuntimeError(f"Google Calendar error {res.status}: {data}")
                EventLog.objects.create(
                    user=self.cred.user, agent=self.cred.agent, credential=self.cred, operation="update",
                    external_event_id=event_id, summary=payload.get("summary", data.get("summary","")),
                    description=payload.get("description", data.get("description","")),
                    location=payload.get("location", data.get("location","")),
                    start_utc=payload.get("start_utc", (data.get("start") or {}).get("dateTime")),
                    end_utc=payload.get("end_utc", (data.get("end") or {}).get("dateTime")),
                    timezone="UTC",
                    attendees=_attendees_list(payload.get("attendees", [])),
                    payload=data,
                )
                return data


# ------------------------
# Microsoft Graph Calendar
# ------------------------

class MicrosoftCalendarClient:
    def __init__(self, cred: CalendarCredential):
        self.cred = cred

    async def create_event(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        # When default_calendar_id is blank, POST /me/events creates on default calendar
        base_url = "https://graph.microsoft.com/v1.0"
        if self.cred.default_calendar_id:
            url = f"{base_url}/me/calendars/{self.cred.default_calendar_id}/events"
        else:
            url = f"{base_url}/me/events"

        headers = {"Authorization": f"Bearer {self.cred.access_token}", "Content-Type": "application/json"}
        body = {
            "subject": payload["summary"],
            "body": {"contentType": "HTML", "content": payload.get("description", "")},
            "start": {"dateTime": payload["start_utc"], "timeZone": "UTC"},
            "end": {"dateTime": payload["end_utc"], "timeZone": "UTC"},
            "attendees": [{"emailAddress": {"address": e}, "type": "required"} for e in _attendees_list(payload.get("attendees", []))],
            "location": {"displayName": payload.get("location", "")},
        }

        async with aiohttp.ClientSession() as session:
            async with session.post(url, headers=headers, json=body) as res:
                data = await res.json()
                if res.status not in (200, 201):
                    raise RuntimeError(f"Microsoft Graph error {res.status}: {data}")
                EventLog.objects.create(
                    user=self.cred.user, agent=self.cred.agent, credential=self.cred, operation="create",
                    external_event_id=data.get("id",""), summary=payload["summary"],
                    description=payload.get("description",""), location=payload.get("location",""),
                    start_utc=payload["start_utc"], end_utc=payload["end_utc"],
                    timezone="UTC", attendees=_attendees_list(payload.get("attendees", [])),
                    payload=data,
                )
                return data

    async def update_event(self, event_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        base_url = "https://graph.microsoft.com/v1.0"
        url = f"{base_url}/me/events/{event_id}"
        headers = {"Authorization": f"Bearer {self.cred.access_token}", "Content-Type": "application/json"}

        body: Dict[str, Any] = {}
        if "summary" in payload:
            body["subject"] = payload["summary"]
        if "description" in payload:
            body["body"] = {"contentType": "HTML", "content": payload["description"]}
        if "start_utc" in payload:
            body["start"] = {"dateTime": payload["start_utc"], "timeZone": "UTC"}
        if "end_utc" in payload:
            body["end"] = {"dateTime": payload["end_utc"], "timeZone": "UTC"}
        if "attendees" in payload:
            body["attendees"] = [{"emailAddress": {"address": e}, "type": "required"} for e in _attendees_list(payload["attendees"])]
        if "location" in payload:
            body["location"] = {"displayName": payload["location"]}

        async with aiohttp.ClientSession() as session:
            async with session.patch(url, headers=headers, json=body) as res:
                # Graph returns 200 with the updated event, or 204 sometimes on PATCH
                data = await res.json() if res.status != 204 else {}
                if res.status not in (200, 204):
                    raise RuntimeError(f"Microsoft Graph error {res.status}: {data}")
                EventLog.objects.create(
                    user=self.cred.user, agent=self.cred.agent, credential=self.cred, operation="update",
                    external_event_id=event_id, summary=payload.get("summary", ""),
                    description=payload.get("description",""), location=payload.get("location",""),
                    start_utc=payload.get("start_utc", ""), end_utc=payload.get("end_utc", ""),
                    timezone="UTC", attendees=_attendees_list(payload.get("attendees", [])),
                    payload=data,
                )
                return data


# ------------------------
# Apple Calendar via ICS (email)
# ------------------------

class AppleCalendarICS:
    """
    Apple Calendar: email an ICS invite/update.
    Uses EmailMessage (your Django EMAIL_* backend), sending from:
      - cred.email_credential.account_email (preferred), or
      - cred.ics_sender_email
    """
    def __init__(self, cred: CalendarCredential):
        self.cred = cred

    async def create_event(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        ics = build_ics(payload, method="REQUEST")
        subject = payload.get("summary", "Meeting")
        from_email = _resolve_from_email(self.cred)
        eml = EmailMessage(subject=subject, body="See attached invite.", from_email=from_email, to=_attendees_list(payload.get("attendees", [])))
        eml.attach("invite.ics", ics, "text/calendar; method=REQUEST")
        eml.send(fail_silently=False)
        EventLog.objects.create(
            user=self.cred.user, agent=self.cred.agent, credential=self.cred, operation="create",
            external_event_id="", summary=payload["summary"], description=payload.get("description",""),
            location=payload.get("location",""), start_utc=payload["start_utc"], end_utc=payload["end_utc"],
            timezone="UTC", attendees=_attendees_list(payload.get("attendees", [])), payload={"transport": "email_ics"},
        )
        return {"sent": True, "transport": "email_ics"}

    async def update_event(self, event_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        ics = build_ics(payload, method="REQUEST", uid=event_id)
        subject = f"Update: {payload.get('summary','Meeting')}"
        from_email = _resolve_from_email(self.cred)
        eml = EmailMessage(subject=subject, body="Updated invite attached.", from_email=from_email, to=_attendees_list(payload.get("attendees", [])))
        eml.attach("invite.ics", ics, "text/calendar; method=REQUEST")
        eml.send(fail_silently=False)
        EventLog.objects.create(
            user=self.cred.user, agent=self.cred.agent, credential=self.cred, operation="update",
            external_event_id=event_id, summary=payload.get("summary",""), description=payload.get("description",""),
            location=payload.get("location",""), start_utc=payload.get("start_utc",""), end_utc=payload.get("end_utc",""),
            timezone="UTC", attendees=_attendees_list(payload.get("attendees", [])), payload={"transport": "email_ics"},
        )
        return {"sent": True, "transport": "email_ics"}


def _resolve_from_email(cred: CalendarCredential) -> str:
    ec: Optional[EmailCredential] = cred.email_credential
    if ec and ec.account_email:
        return ec.account_email
    return cred.ics_sender_email or "no-reply@example.com"


def build_ics(payload: Dict[str, Any], *, method: str, uid: Optional[str] = None) -> str:
    # Minimal ICS string (RFC 5545)
    _uid = uid or f"mcp-{int(now().timestamp())}@mcp.local"
    def _z(s: str) -> str:
        # Expecting ISO8601 "YYYY-MM-DDTHH:MM:SSZ"
        return (
            s.replace("-", "")
             .replace(":", "")
             .replace("+00:00", "Z")
             .replace(".000Z", "Z")
        )

    lines = [
        "BEGIN:VCALENDAR",
        "PRODID:-//mcp//EN",
        "VERSION:2.0",
        f"METHOD:{method}",
        "BEGIN:VEVENT",
        f"UID:{_uid}",
        f"DTSTAMP:{now().strftime('%Y%m%dT%H%M%SZ')}",
        f"DTSTART:{_z(payload['start_utc'])}",
        f"DTEND:{_z(payload['end_utc'])}",
        f"SUMMARY:{payload['summary']}",
        f"DESCRIPTION:{payload.get('description','')}",
        f"LOCATION:{payload.get('location','')}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines)
