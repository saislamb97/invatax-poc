"""
Modernized and improved PDF export utilities for chat transcripts.

Enhancements:
- Cleaner architecture & naming
- Consolidated constants
- Safe text rendering to avoid Flowable overflow
- Centralized page/layout settings
- Modern type annotations
- Better defensive programming against missing fonts
- Consistent styling & spacing
"""

from __future__ import annotations

from io import BytesIO
from typing import Iterable, Optional, List
import html
from datetime import datetime

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.units import cm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
)
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from agent.models import Agent
from memory.models import Visitor, Chat
from user.models import ApiUser


# ==========================================================
# Global PDF settings
# ==========================================================
PAGE_MARGINS = dict(
    leftMargin=1.7 * cm,
    rightMargin=1.7 * cm,
    topMargin=1.8 * cm,
    bottomMargin=1.6 * cm,
)

CHAT_TABLE_COL1 = 3.6 * cm
CHAT_TABLE_COL2 = 12.0 * cm


# ==========================================================
# Fonts & Styles
# ==========================================================
def _register_unicode_fonts() -> str:
    """
    Register DejaVuSans (wide Unicode coverage) when available,
    otherwise fall back to Helvetica.
    """
    try:
        pdfmetrics.registerFont(TTFont("DejaVuSans", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"))
        try:
            pdfmetrics.registerFont(TTFont("DejaVuSans-Bold", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"))
        except Exception:
            pass
        return "DejaVuSans"
    except Exception:
        return "Helvetica"


_BASE_FONT = _register_unicode_fonts()
_styles = getSampleStyleSheet()

TITLE = ParagraphStyle(
    name="Title",
    parent=_styles["Title"],
    fontName=_BASE_FONT,
    fontSize=18,
    leading=22,
    spaceAfter=10,
)

H2 = ParagraphStyle(
    name="H2",
    parent=_styles["Heading2"],
    fontName=_BASE_FONT,
    spaceBefore=10,
    spaceAfter=8,
)

BODY = ParagraphStyle(
    name="Body",
    parent=_styles["BodyText"],
    fontName=_BASE_FONT,
    leading=17,
)

LABEL = ParagraphStyle(
    name="Label",
    parent=BODY,
    fontName="DejaVuSans-Bold" if _BASE_FONT == "DejaVuSans" else "Helvetica-Bold",
)

SMALL_RIGHT = ParagraphStyle(
    name="SmallRight",
    parent=BODY,
    fontSize=9,
    leading=12,
    alignment=TA_RIGHT,
    textColor=colors.HexColor("#6B7280"),
)


# ==========================================================
# Helpers — Safe Paragraphs
# ==========================================================
def _safe_paragraph(text: Optional[str], style: ParagraphStyle = BODY) -> Paragraph:
    """
    Creates a Paragraph but clamps extremely long texts to avoid
    ReportLab Flowable overflow. Preserves <br/> and escapes HTML.
    """
    raw = (text or "").strip()
    if not raw:
        raw = "-"

    # Escape HTML, preserve newlines
    escaped = html.escape(raw).replace("\n", "<br/>")

    # Hard clamp extremely long strings to avoid 10k-point tall blocks
    MAX_CHARS = 20000
    if len(escaped) > MAX_CHARS:
        escaped = escaped[:MAX_CHARS] + "<br/><i>[truncated]</i>"

    return Paragraph(escaped, style)


def _fmt_label(text: str) -> Paragraph:
    return _safe_paragraph(text, LABEL)


# ==========================================================
# Key/Value metadata table
# ==========================================================
def _kv_table(rows: List[List[str | Paragraph]]) -> Table:
    table = Table(
        rows,
        hAlign="LEFT",
        colWidths=[CHAT_TABLE_COL1, CHAT_TABLE_COL2],
        splitByRow=1,  # Prevents giant rows from causing overflow
    )

    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3F4F6")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#111827")),
        ("FONTNAME", (0, 0), (-1, 0), LABEL.fontName),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#E5E7EB")),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    return table


# ==========================================================
# Header metadata block
# ==========================================================
def _header_story(
    title: str,
    agent: Agent,
    api_user: Optional[ApiUser],
    visitor: Optional[Visitor],
) -> List:
    story = [
        Paragraph(title, TITLE),
        Spacer(1, 6),
    ]

    rows = [
        ["Section", "Details"],
        ["Agent Name", _safe_paragraph(agent.name)],
        ["Agent ID", _safe_paragraph(str(agent.bot_id))],
        ["Company", _safe_paragraph(agent.company)],
        ["Agent Created", _safe_paragraph(agent.created_at.strftime("%Y-%m-%d %H:%M") if agent.created_at else "-")],
    ]

    if api_user:
        rows += [
            ["External User ID", _safe_paragraph(api_user.external_user_id)],
            ["API Client", _safe_paragraph(getattr(api_user.api_auth, "name", "-"))],
        ]

    if visitor:
        rows += [
            ["Visitor Thread", _safe_paragraph(visitor.thread_id)],
            ["Visitor Created", _safe_paragraph(visitor.created_at.strftime("%Y-%m-%d %H:%M"))],
        ]

    story.append(_kv_table(rows))
    story.append(Spacer(1, 12))
    return story


# ==========================================================
# Chat block
# ==========================================================
def _chat_block(chat: Chat, index: int) -> List:
    timestamp = chat.created_at.strftime("%Y-%m-%d %H:%M") if chat.created_at else "-"

    header = Table(
        [[
            _safe_paragraph(f"Chat #{index}", LABEL),
            Paragraph(html.escape(timestamp), SMALL_RIGHT),
        ]],
        colWidths=[8 * cm, 7 * cm],
        hAlign="LEFT",
        splitByRow=1,
    )

    header.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#EEF2FF")),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#C7D2FE")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))

    rows = [
        [_fmt_label("Query"),  _safe_paragraph(chat.query)],
        [_fmt_label("Answer"), _safe_paragraph(chat.answer)],
    ]

    table = Table(
        rows,
        colWidths=[CHAT_TABLE_COL1, CHAT_TABLE_COL2],
        hAlign="LEFT",
        splitByRow=1,
    )

    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#E5E7EB")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F9FAFB")),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    return [
        header,
        Spacer(1, 4),
        table,
        Spacer(1, 12),
    ]


# ==========================================================
# Header / footer drawing
# ==========================================================
def _page_header_footer(title: str, agent: Agent):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    agent_line = f"{agent.name}" + (f" · {agent.company}" if agent.company else "")

    def header(canvas, doc):
        canvas.saveState()
        canvas.setFont(_BASE_FONT, 9)
        canvas.setFillColor(colors.HexColor("#374151"))

        canvas.drawString(doc.leftMargin, doc.height + doc.topMargin - 10, title)

        right = f"{agent_line} — {timestamp}"
        w = canvas.stringWidth(right, _BASE_FONT, 9)
        canvas.drawString(doc.leftMargin + doc.width - w, doc.height + doc.topMargin - 10, right)
        canvas.restoreState()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(_BASE_FONT, 9)
        canvas.setFillColor(colors.HexColor("#6B7280"))

        page_str = f"Page {doc.page}"
        w = canvas.stringWidth(page_str, _BASE_FONT, 9)
        canvas.drawString(doc.leftMargin + (doc.width - w) / 2, 1 * cm, page_str)
        canvas.restoreState()

    return header, footer


# ==========================================================
# Public API
# ==========================================================
def render_visitor_pdf(
    agent: Agent,
    api_user: Optional[ApiUser],
    visitor: Visitor,
    chats: Iterable[Chat],
) -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, **PAGE_MARGINS)

    story: List = _header_story("Visitor Conversation Transcript", agent, api_user, visitor)
    story.append(Paragraph("Chats", H2))

    for i, chat in enumerate(chats, start=1):
        story.extend(_chat_block(chat, i))

    header, footer = _page_header_footer("Visitor Conversation Transcript", agent)
    doc.build(story, onFirstPage=header, onLaterPages=footer)

    return buf.getvalue()


def render_chat_pdf(
    agent: Agent,
    api_user: Optional[ApiUser],
    visitor: Optional[Visitor],
    chat: Chat,
) -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, **PAGE_MARGINS)

    story: List = _header_story("Single Chat", agent, api_user, visitor)
    story.append(Paragraph("Chat", H2))
    story.extend(_chat_block(chat, 1))

    header, footer = _page_header_footer("Single Chat", agent)
    doc.build(story, onFirstPage=header, onLaterPages=footer)

    return buf.getvalue()
