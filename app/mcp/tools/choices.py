# mcp/tools/choices.py

from typing import Dict

# ============================
# AGENT TOOLS
# ============================

AGENT_TOOLS: Dict[str, Dict[str, str]] = {
    "retrieve_knowledge": {
        "label": "Retrieve Knowledge",
        "description": "Retrieve knowledge from stored documents, memory, or RAG pipeline.",
    },
    "calculate_math_expression": {
        "label": "Calculate Math Expression",
        "description": "Perform arithmetic or symbolic math calculations.",
    },
    "search_wikipedia": {
        "label": "Wikipedia Search",
        "description": "Fetch knowledge from Wikipedia articles.",
    },
    "send_message": {
        "label": "Send Message",
        "description": "Send a text message via WhatsApp, Messenger, Instagram, or Telegram using an agent bot.",
    },
    "create_calendar_event": {
        "label": "Create Calendar Event",
        "description": "Create a new event in Google Calendar, Microsoft Outlook, or Apple Calendar (via ICS email).",
    },
    "update_calendar_event": {
        "label": "Update Calendar Event",
        "description": "Update an existing event in Google Calendar, Microsoft Outlook, or Apple Calendar (via ICS email).",
    },
}

AGENT_TOOL_CHOICES = sorted((key, cfg["label"]) for key, cfg in AGENT_TOOLS.items())
AGENT_TOOL_DESCRIPTIONS = {key: cfg["description"] for key, cfg in AGENT_TOOLS.items()}

def default_agent_tools() -> list[str]:
    """Minimal, safe defaults for conversational agents."""
    return ["retrieve_knowledge", "calculate_math_expression", "search_wikipedia"]


# ============================
# ANALYSIS TOOLS
# ============================

ANALYSIS_TOOLS: Dict[str, Dict[str, str]] = {
    "analytic_counts": {
        "label": "Chat Counts & Visitors",
        "description": "Summarize overall chat activity volume, unique visitors, and per-bot message counts within a timeframe.",
    },
    "analytic_messages_per_day": {
        "label": "Messages Per Day",
        "description": "Return a daily time-series of chat messages per bot, useful for trend lines and activity plots.",
    },
    "analytic_top_question_kinds": {
        "label": "Top Question Categories",
        "description": "Categorize and count the most common user questions (billing, pricing, tech, account, etc.) in recent chats.",
    },
}

ANALYSIS_TOOL_CHOICES = sorted((key, cfg["label"]) for key, cfg in ANALYSIS_TOOLS.items())
ANALYSIS_TOOL_DESCRIPTIONS = {key: cfg["description"] for key, cfg in ANALYSIS_TOOLS.items()}

def default_analysis_tools() -> list[str]:
    """Safe defaults for analysis sessions."""
    return ["analytic_counts", "analytic_messages_per_day"]
