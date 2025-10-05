import io
from django.utils import timezone
from memory.models import Chat
from django.utils import timezone
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, HRFlowable
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

# ================================
# Helpers for downloads/deletes Chat
# ================================

def _to_html(text: str) -> str:
    """Markdown → HTML with <br> fallback."""
    try:
        import markdown as _md
        return _md.markdown(text or "", extensions=["nl2br"])
    except Exception:
        from html import escape
        return (escape(text or "")).replace("\n", "<br/>")


# ---------- PDF helper ----------
def generate_pdf_chat(bot_id: str, visitor_id: str):
    
    # lazy import is already at top-level; keep try/except in case runtime lacks reportlab
    try:
        _ = letter  # touch to ensure reportlab imports exist
    except Exception:
        return {"_error": "reportlab_missing"}

    # pull conversation (ownership enforced by callers)
    rows = (
        Chat.objects
        .filter(agent__bot_id=bot_id)
        .filter(visitor_id=visitor_id)
        .order_by("created_at")
    )
    if not rows.exists():
        return None

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, rightMargin=72, leftMargin=72, topMargin=72, bottomMargin=72)

    styles = getSampleStyleSheet()
    title_style = styles["Title"]
    normal_style = styles["Normal"]

    message_style = ParagraphStyle(
        name="MessageStyle", parent=normal_style, fontSize=11, leading=16,
        leftIndent=10, rightIndent=10, spaceBefore=8, spaceAfter=6,
    )
    user_box = ParagraphStyle(
        "UserBox", parent=message_style, backColor=colors.whitesmoke,
        borderPadding=(6, 6, 6), borderWidth=0.25, borderColor=colors.lightgrey,
    )
    agent_box = ParagraphStyle(
        "AgentBox", parent=message_style, backColor=colors.lightblue,
        borderPadding=(6, 6, 6), borderWidth=0.25, borderColor=colors.lightgrey,
    )
    ts_style = ParagraphStyle(
        name="TimestampStyle", parent=normal_style, fontSize=8, textColor=colors.gray, italic=True, leftIndent=12
    )

    elements = []
    elements.append(Paragraph("🧠 Chat Conversation Log", title_style))
    elements.append(Spacer(1, 14))

    generation_date = timezone.localtime().strftime("%d/%m/%Y %I:%M %p")
    first = rows.first()
    visitor_id = getattr(first, "visitor_id", "") or (first.meta or {}).get("visitor_id") or visitor_id
    meta_html = (
        f"<b>Agent:</b> {bot_id}<br/>"
        f"<b>Visitor:</b> {visitor_id}<br/>"
        f"<b>Date:</b> {generation_date}"
    )
    elements.append(Paragraph(meta_html, normal_style))
    elements.append(Spacer(1, 16))

    elements.append(Paragraph(f"<b>Total Messages:</b> {rows.count()}", normal_style))
    elements.append(Spacer(1, 20))
    elements.append(HRFlowable(width="100%", thickness=1, color=colors.grey))
    elements.append(Spacer(1, 12))

    for r in rows:
        ts = timezone.localtime(r.created_at).strftime("%d/%m/%Y %I:%M %p") if r.created_at else "N/A"
        if r.query:
            elements.append(Paragraph("<b>User:</b>", normal_style))
            elements.append(Paragraph(_to_html(r.query), user_box))
            elements.append(Paragraph(f"Sent at: {ts}", ts_style))
            elements.append(Spacer(1, 6))
        if r.answer:
            elements.append(Paragraph("<b>Agent:</b>", normal_style))
            elements.append(Paragraph(_to_html(r.answer), agent_box))
            elements.append(Paragraph(f"Sent at: {ts}", ts_style))
            elements.append(Spacer(1, 10))

        elements.append(HRFlowable(width="85%", thickness=0.5, color=colors.lightgrey))
        elements.append(Spacer(1, 8))

    doc.build(elements)
    pdf = buf.getvalue()
    buf.close()
    return pdf

