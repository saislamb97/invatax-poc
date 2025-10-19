# api/pdf.py
from __future__ import annotations
from io import BytesIO
from typing import Iterable, Optional
from datetime import datetime
import json
import html
import zipfile  # NEW
from django.http import HttpResponse  # NEW

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
from reportlab.lib import colors

from agent.models import Agent
from memory.models import Visitor, Chat
from user.models import ApiUser

_styles = getSampleStyleSheet()
TITLE = ParagraphStyle(
    "Title", parent=_styles["Title"], fontSize=18, leading=22, spaceAfter=12, alignment=TA_LEFT
)
H2 = ParagraphStyle("H2", parent=_styles["Heading2"], spaceBefore=6, spaceAfter=6)
BODY = ParagraphStyle("Body", parent=_styles["BodyText"], leading=18)
MONO = ParagraphStyle("Mono", parent=BODY, fontName="Courier", leading=16)

def _info_table(rows):
    t = Table(rows, hAlign="LEFT", colWidths=[3.5 * cm, 12 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3F4F6")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#111827")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#E5E7EB")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
    ]))
    return t

def _header_story(title: str, agent: Agent, api_user: Optional[ApiUser], visitor: Optional[Visitor]) -> list:
    story = [Paragraph(title, TITLE), Spacer(1, 6)]
    rows = [["Section", "Details"]]
    # Agent
    rows += [
        ["Agent Name", agent.name],
        ["Agent ID", str(agent.bot_id)],
        ["Company", agent.company or "-"],
        ["Created", agent.created_at.strftime("%Y-%m-%d %H:%M") if agent.created_at else "-"],
    ]
    # ApiUser
    if api_user:
        rows += [
            ["External User ID", api_user.external_user_id],
            ["Api Client", api_user.api_client.name],
        ]
    # Visitor
    if visitor:
        rows += [
            ["Visitor Thread", visitor.thread_id],
            ["Visitor Origin", visitor.origin or "-"],
            ["Visitor IP", visitor.ip_address or "-"],
            ["Visitor Created", visitor.created_at.strftime("%Y-%m-%d %H:%M")],
        ]
    story.append(_info_table(rows))
    story.append(Spacer(1, 12))
    return story

def _fmt_text(value: Optional[str]) -> Paragraph:
    txt = html.escape(value or "-").replace("\n", "<br/>")
    return Paragraph(txt, BODY)

def _fmt_json(value) -> Paragraph:
    if value is None or value == "":
        return Paragraph("-", BODY)
    try:
        if isinstance(value, (dict, list)):
            j = json.dumps(value, ensure_ascii=False, indent=2)
        elif isinstance(value, str):
            try:
                parsed = json.loads(value)
                j = json.dumps(parsed, ensure_ascii=False, indent=2)
            except Exception:
                j = value
        else:
            j = str(value)
    except Exception:
        j = str(value)
    j = html.escape(j).replace("\n", "<br/>")
    return Paragraph(j, MONO)

def _chat_table(chat: Chat) -> Table:
    """Build a labeled 2-column table for one chat with all required fields."""
    when = chat.created_at.strftime("%Y-%m-%d %H:%M") if chat.created_at else "-"

    # Extract question_type (if present)
    qtype = ""
    try:
        mt = chat.meta or {}
        if isinstance(mt, dict) and isinstance(mt.get("question_type"), list):
            qtype = ", ".join([str(x) for x in mt["question_type"] if x])
        elif hasattr(chat, "question_type"):
            # in case you ever add a serializer field
            q = chat.question_type
            if isinstance(q, list):
                qtype = ", ".join([str(x) for x in q if x])
            elif isinstance(q, str):
                qtype = q
    except Exception:
        qtype = ""

    rows = [
        ["ID", _fmt_text(str(chat.id))],
        ["Created At", _fmt_text(when)],
        ["Query", _fmt_text(chat.query or "-")],
        ["Answer", _fmt_text(chat.answer or "-")],
        ["Question Type", _fmt_text(qtype or "-")],  # helpful hint up front
        ["Meta", _fmt_json(chat.meta)],
        ["Citations", _fmt_json(chat.citations)],
    ]

    t = Table(rows, hAlign="LEFT", colWidths=[3.5 * cm, 12 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F9FAFB")),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#374151")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#E5E7EB")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (1, 0), (1, -1), colors.white),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t

def render_visitor_pdf(agent: Agent, api_user: Optional[ApiUser], visitor: Visitor, chats: Iterable[Chat]) -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=1.7*cm, rightMargin=1.7*cm, topMargin=1.4*cm, bottomMargin=1.4*cm
    )
    story = _header_story("Visitor Conversation Transcript", agent, api_user, visitor)
    story.append(Paragraph("Chats", H2))

    for chat in chats:
        story.append(KeepTogether([_chat_table(chat)]))
        story.append(Spacer(1, 10))

    doc.build(story)
    return buf.getvalue()

def render_chat_pdf(agent: Agent, api_user: Optional[ApiUser], visitor: Optional[Visitor], chat: Chat) -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=1.7*cm, rightMargin=1.7*cm, topMargin=1.4*cm, bottomMargin=1.4*cm
    )
    story = _header_story("Single Chat", agent, api_user, visitor)
    story.append(Paragraph("Chat", H2))
    story.append(_chat_table(chat))
    doc.build(story)
    return buf.getvalue()
