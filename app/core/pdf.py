from __future__ import annotations
from typing import Iterable, Optional, List
from weasyprint import HTML
from datetime import datetime
from io import BytesIO
import markdown2
import pygments
import re
from pygments.lexers import guess_lexer, TextLexer
from pygments.formatters import HtmlFormatter

from agent.models import Agent
from memory.models import Visitor, Chat
from user.models import ApiUser


# ----------------------------------------------------------
# Markdown → HTML with syntax highlighting
# ----------------------------------------------------------

def _markdown_to_html(md: str) -> str:
    if not md:
        return "<p>-</p>"

    html = markdown2.markdown(
        md,
        extras=[
            "fenced-code-blocks",
            "break-on-newline",
            "strike",
            "underline",
            "tables",
        ]
    )

    # Highlight fenced code blocks
    def highlight(match):
        code = match.group(1)
        try:
            lexer = guess_lexer(code)
        except Exception:
            lexer = TextLexer()

        formatter = HtmlFormatter(style="friendly")
        return f'<div class="code-block">{pygments.highlight(code, lexer, formatter)}</div>'

    html = re.sub(r"<pre><code>(.*?)</code></pre>", highlight, html, flags=re.S)
    return html


# ----------------------------------------------------------
# Metadata builder
# ----------------------------------------------------------

def _meta(agent: Agent, api_user: Optional[ApiUser], visitor: Optional[Visitor]):
    m = [
        ("Agent Name", agent.name or "-"),
        ("Agent ID", str(agent.bot_id)),
        ("Company", agent.company or "-"),
        ("Created", agent.created_at.strftime("%Y-%m-%d %H:%M")),
    ]
    if api_user:
        m.append(("External User ID", api_user.external_user_id))
        m.append(("API Client", getattr(api_user.api_auth, "name", "-")))
    if visitor:
        m.append(("Visitor Thread", visitor.thread_id))
        m.append(("Visitor Created", visitor.created_at.strftime("%Y-%m-%d %H:%M")))
    return m


# ----------------------------------------------------------
# Chat struct builder
# ----------------------------------------------------------

def _prepare_chat(chat: Chat, index: int):
    return dict(
        index=index,
        id=chat.id,
        timestamp=chat.created_at.strftime("%Y-%m-%d %H:%M"),
        query_html=_markdown_to_html(chat.query),
        answer_html=_markdown_to_html(chat.answer),
    )


# ----------------------------------------------------------
# Improved Version D — Clean Professional Light Mode
# ----------------------------------------------------------

def _render_html(title: str, metadata: list, chats: list) -> str:
    css = """
    <style>

    @font-face {
        font-family: "NotoSans";
        src: local("Noto Sans"),
             url("file:///usr/share/fonts/truetype/noto/NotoSans-Regular.ttf");
    }
    @font-face {
        font-family: "NotoSans";
        font-weight: bold;
        src: local("Noto Sans Bold"),
             url("file:///usr/share/fonts/truetype/noto/NotoSans-Bold.ttf");
    }

    body {
        font-family: "NotoSans", sans-serif;
        margin: 1.8cm;
        background: white;
        color: #111827;
        font-size: 13px;
        line-height: 1.55;
    }

    h1 {
        font-size: 24px;
        margin-bottom: 18px;
        font-weight: bold;
        color: #111827;
    }

    h2 {
        font-size: 18px;
        margin-top: 30px;
        margin-bottom: 12px;
        color: #1f2937;
        border-bottom: 2px solid #e5e7eb;
        padding-bottom: 4px;
    }

    table.meta {
        width: 100%;
        border-collapse: collapse;
        margin-top: 10px;
        margin-bottom: 26px;
        font-size: 13px;
    }

    table.meta th {
        background: #f3f4f6;
        padding: 8px;
        text-align: left;
        font-weight: bold;
        border-bottom: 1px solid #e5e7eb;
    }

    table.meta td {
        padding: 8px;
        border-bottom: 1px solid #f0f0f0;
    }

    /* Chat header */
    .chat-header {
        margin-top: 28px;
        padding: 10px 12px;
        background: #eef2ff;
        border: 1px solid #c7d2fe;
        border-radius: 6px;
        display: flex;
        justify-content: space-between;
        font-weight: bold;
        color: #1e3a8a;
    }

    .label {
        margin-top: 16px;
        font-weight: bold;
        color: #111827;
        font-size: 14px;
    }

    .markdown p {
        margin: 6px 0;
        text-align: justify;
    }

    /* Code block container */
    .code-block {
        margin: 10px 0;
    }

    /* Pygments (friendly theme) override for cleaner look */
    pre {
        background: #f3f4f6 !important;
        padding: 12px !important;
        border-radius: 6px;
        border-left: 4px solid #9ca3af !important;
        overflow-x: auto;
        font-size: 12.5px !important;
    }

    code {
        font-family: "Courier New", monospace;
    }

    </style>
    """

    html = f"<html><head>{css}</head><body>"
    html += f"<h1>{title}</h1>"

    # Metadata Table
    html += "<h2>Metadata</h2>"
    html += "<table class='meta'><tr><th>Field</th><th>Value</th></tr>"
    for label, value in metadata:
        html += f"<tr><td>{label}</td><td>{value}</td></tr>"
    html += "</table>"

    # Chat Blocks
    html += "<h2>Chats</h2>"
    for c in chats:
        html += f"""
        <div class='chat-header'>
            <div>Chat #{c['index']} — ID {c['id']}</div>
            <div>{c['timestamp']}</div>
        </div>

        <div class='label'>Query</div>
        <div class='markdown'>{c['query_html']}</div>

        <div class='label'>Answer</div>
        <div class='markdown'>{c['answer_html']}</div>
        """

    html += "</body></html>"
    return html


# ----------------------------------------------------------
# Public API
# ----------------------------------------------------------

def render_visitor_pdf(agent, api_user, visitor, chats: Iterable[Chat]) -> bytes:
    html_string = _render_html(
        "Visitor Conversation Transcript",
        metadata=_meta(agent, api_user, visitor),
        chats=[_prepare_chat(c, i) for i, c in enumerate(chats, start=1)],
    )
    return HTML(string=html_string).write_pdf()


def render_chat_pdf(agent, api_user, visitor, chat: Chat) -> bytes:
    html_string = _render_html(
        "Single Chat",
        metadata=_meta(agent, api_user, visitor),
        chats=[_prepare_chat(chat, 1)],
    )
    return HTML(string=html_string).write_pdf()
