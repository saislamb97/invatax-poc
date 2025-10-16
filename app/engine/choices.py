# mcp/tools/choices.py

from typing import Any, Dict, List, Tuple

# ============================
# AGENT TOOLS (metadata)
# ============================
AGENT_TOOLS: Dict[str, Dict[str, str]] = {
    # Math / utilities
    "calculate_math_expression": {
        "label": "Calculate Math Expression",
        "description": "Perform arithmetic or basic symbolic calculations.",
    },

    # Web & Wikipedia
    "search_wikipedia": {
        "label": "Wikipedia Search",
        "description": "Find a topic and return a brief 1–2 sentence summary from Wikipedia.",
    },
    "web_search": {
        "label": "Web Search",
        "description": "Search the web (DuckDuckGo/SerpAPI) and return top links with snippets.",
    },
    "web_fetch": {
        "label": "Fetch Web Page",
        "description": "Fetch a URL and extract a clean, readable text summary with metadata.",
    },
}

# Sorted choices for forms/UX (value, label)
AGENT_TOOL_CHOICES: List[Tuple[str, str]] = sorted(
    (key, cfg["label"]) for key, cfg in AGENT_TOOLS.items()
)

# Flat description map for planner prompts
AGENT_TOOL_DESCRIPTIONS: Dict[str, str] = {
    key: cfg["description"] for key, cfg in AGENT_TOOLS.items()
}

def default_agent_tools() -> List[str]:
    """
    Minimal, safe defaults for conversational agents.
    (Leave messaging/calendar off by default; enable per-agent if needed.)
    """
    return ["calculate_math_expression", "search_wikipedia", "web_search", "web_fetch"]