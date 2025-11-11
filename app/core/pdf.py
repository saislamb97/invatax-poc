from __future__ import annotations

from io import BytesIO
from typing import Iterable, Optional
import html
import json
from datetime import datetime

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from agent.models import Agent
from memory.models import Visitor, Chat
from user.models import ApiUser

# ==========================================================
# Fonts & Styles
# ==========================================================
def _register_unicode_fonts() -> str:
    """
    Try to register DejaVuSans (widespread on Linux). Fall back to Helvetica if missing.
    Returns the base font name to use in styles.
    """
    if TTFont is None:
        return "Helvetica"
    try:
        # Common locations; adjust if you vendor fonts in your project.
        # If available, we register regular and bold; otherwise the fallback still works.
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
    "Title",
    parent=_styles["Title"],
    fontName=_BASE_FONT if _BASE_FONT != "Helvetica" else _styles["Title"].fontName,
    fontSize=18,
    leading=22,
    spaceAfter=12,
    alignment=TA_LEFT,
)
H2 = ParagraphStyle(
    "H2",
    parent=_styles["Heading2"],
    fontName=_BASE_FONT,
    spaceBefore=8,
    spaceAfter=8,
)
BODY = ParagraphStyle(
    "Body",
    parent=_styles["BodyText"],
    fontName=_BASE_FONT,
    leading=18,
)
LABEL = ParagraphStyle(
    "Label",
    parent=BODY,
    fontName="DejaVuSans-Bold" if _BASE_FONT == "DejaVuSans" else "Helvetica-Bold",
)
SMALL_RIGHT = ParagraphStyle(
    "SmallRight",
    parent=BODY,
    fontSize=9,
    leading=12,
    alignment=TA_RIGHT,
    textColor=colors.HexColor("#6B7280"),
)

# ==========================================================
# Helpers
# ==========================================================
def _fmt_text(value: Optional[str]) -> Paragraph:
    txt = html.escape((value or "").strip() or "-").replace("\n", "<br/>")
    return Paragraph(txt, BODY)

def _fmt_label(value: str) -> Paragraph:
    return Paragraph(html.escape(value), LABEL)

def _kv_table(rows, col1=3.5*cm, col2=12*cm) -> Table:
    t = Table(rows, hAlign="LEFT", colWidths=[col1, col2])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3F4F6")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#111827")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#E5E7EB")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t

def _header_story(title: str, agent: Agent, api_user: Optional[ApiUser], visitor: Optional[Visitor]) -> list:
    story = [Paragraph(title, TITLE), Spacer(1, 6)]
    rows = [["Section", "Details"]]
    # Agent
    rows += [
        ["Agent Name", _fmt_text(agent.name or "-")],
        ["Agent ID", _fmt_text(str(agent.bot_id))],
        ["Company", _fmt_text(agent.company or "-")],
        ["Agent Created", _fmt_text(agent.created_at.strftime("%Y-%m-%d %H:%M") if agent.created_at else "-")],
    ]
    # ApiUser
    if api_user:
        rows += [
            ["External User ID", _fmt_text(api_user.external_user_id)],
            ["API Client", _fmt_text(getattr(api_user.api_auth, "name", "-"))],
        ]
    # Visitor
    if visitor:
        rows += [
            ["Visitor Thread", _fmt_text(visitor.thread_id)],
            ["Visitor Created", _fmt_text(visitor.created_at.strftime("%Y-%m-%d %H:%M"))],
        ]
    story.append(_kv_table(rows))
    story.append(Spacer(1, 12))
    return story

def _chat_block(chat: Chat, idx: int) -> list:
    """
    A visually clear block for a single chat:
      - Slim header row with Chat # and timestamp
      - Query + Answer rows
    """
    when = chat.created_at.strftime("%Y-%m-%d %H:%M") if chat.created_at else "-"
    header = Table(
        [[Paragraph(f"Chat #{idx}", LABEL), Paragraph(html.escape(when), SMALL_RIGHT)]],
        hAlign="LEFT",
        colWidths=[8.0*cm, 7.5*cm],
    )
    header.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#EEF2FF")),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#111827")),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#C7D2FE")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    rows = [
        [_fmt_label("Query"),  _fmt_text(chat.query or "-")],
        [_fmt_label("Answer"), _fmt_text(chat.answer or "-")],
    ]
    table = Table(rows, hAlign="LEFT", colWidths=[3.5*cm, 12*cm])
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#E5E7EB")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F9FAFB")),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#374151")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    return [header, Spacer(1, 4), table, Spacer(1, 10)]

# ==========================================================
# Page decorations (header/footer)
# ==========================================================
def _page_header_footer(title: str, agent: Agent):
    """
    Returns two callables for SimpleDocTemplate.build(onFirstPage=..., onLaterPages=...).
    Draws a small header with title + agent/company and a footer with page number.
    """
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    company = (agent.company or "").strip()
    agent_line = f"{agent.name}" + (f" · {company}" if company else "")

    def _header(c, doc):
        c.saveState()
        c.setFont(_BASE_FONT if _BASE_FONT != "Helvetica" else "Helvetica", 9)
        c.setFillColor(colors.HexColor("#374151"))
        # Title left
        c.drawString(doc.leftMargin, doc.height + doc.topMargin - 10, f"{title}")
        # Right side: agent + timestamp
        right = f"{agent_line} — {ts}"
        w = c.stringWidth(right, _BASE_FONT if _BASE_FONT != "Helvetica" else "Helvetica", 9)
        c.drawString(doc.width + doc.leftMargin - w, doc.height + doc.topMargin - 10, right)
        c.restoreState()

    def _footer(c, doc):
        c.saveState()
        c.setFont(_BASE_FONT if _BASE_FONT != "Helvetica" else "Helvetica", 9)
        c.setFillColor(colors.HexColor("#6B7280"))
        page_num = f"Page {doc.page}"
        w = c.stringWidth(page_num, _BASE_FONT if _BASE_FONT != "Helvetica" else "Helvetica", 9)
        c.drawString(doc.leftMargin + (doc.width - w) / 2, 1.0 * cm, page_num)
        c.restoreState()

    return _header, _footer

# ==========================================================
# Public API
# ==========================================================
def render_visitor_pdf(agent: Agent, api_user: Optional[ApiUser], visitor: Visitor, chats: Iterable[Chat]) -> bytes:
    """
    Export all chats for a visitor into a single PDF transcript.
    Only includes essential fields (no meta/citations).
    """
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=1.7 * cm,
        rightMargin=1.7 * cm,
        topMargin=1.8 * cm,   # a bit more headroom for header
        bottomMargin=1.6 * cm
    )

    story = _header_story("Visitor Conversation Transcript", agent, api_user, visitor)
    story.append(Paragraph("Chats", H2))

    for idx, chat in enumerate(chats, start=1):
        story.extend(_chat_block(chat, idx))

    first, later = _page_header_footer("Visitor Conversation Transcript", agent)
    doc.build(story, onFirstPage=first, onLaterPages=later)
    return buf.getvalue()

def render_chat_pdf(agent: Agent, api_user: Optional[ApiUser], visitor: Optional[Visitor], chat: Chat) -> bytes:
    """
    Export a single chat into a PDF page (or more, if long).
    Only includes essential fields (no meta/citations).
    """
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=1.7 * cm,
        rightMargin=1.7 * cm,
        topMargin=1.8 * cm,
        bottomMargin=1.6 * cm
    )

    story = _header_story("Single Chat", agent, api_user, visitor)
    story.append(Paragraph("Chat", H2))
    story.extend(_chat_block(chat, 1))

    first, later = _page_header_footer("Single Chat", agent)
    doc.build(story, onFirstPage=first, onLaterPages=later)
    return buf.getvalue()
