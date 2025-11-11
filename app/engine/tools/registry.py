from __future__ import annotations

from typing import Any, Dict
from langchain_core.utils.function_calling import convert_to_openai_tool

# expose context helpers to callers
from .utils import set_tool_context, get_tool_context

# Documents tools
from .documents import (
    documents_list,
    documents_fetch,
    documents_analyze
)

# General tools
from .general import search_wikipedia

AGENT_TOOLS: Dict[str, Any] = {
    # Documents
    "documents_list": documents_list,
    "documents_fetch": documents_fetch,
    "documents_analyze": documents_analyze,
    # General
    "search_wikipedia": search_wikipedia,
}

TOOLS_SCHEMA = [convert_to_openai_tool(t) for t in AGENT_TOOLS.values()]

__all__ = [
    "AGENT_TOOLS",
    "TOOLS_SCHEMA",
    "set_tool_context",
    "get_tool_context",
]
