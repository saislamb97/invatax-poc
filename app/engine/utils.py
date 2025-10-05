from __future__ import annotations

import asyncio, inspect, json, logging, time, regex
from typing import Any, Dict, List, Optional, Tuple
from django.utils.html import strip_tags
from langchain_core.messages import AIMessage, HumanMessage
from agent.models import Agent

log = logging.getLogger(__name__)

# ---------- sentence splitting ----------
_ABBR = {"mr.","mrs.","ms.","dr.","prof.","sr.","jr.","st.","vs.","etc.","e.g.","i.e.","a.m.","p.m.","u.s.","u.k.","no.","inc.","dept.","fig."}
_SENTENCE_END_RE = regex.compile(
    r"""(?<!\b(?:{}))(?<=[.!?؟。！？])(?=\s|["')\]]|$)""".format("|".join(regex.escape(a[:-1]) for a in _ABBR)),
    flags=regex.VERBOSE | regex.IGNORECASE,
)

def extract_sentences(buffer: str) -> Tuple[List[str], str]:
    if not buffer.strip():
        return [], ""
    parts = _SENTENCE_END_RE.split(buffer)
    parts = [p.strip() for p in parts if p.strip()]
    return (parts[:-1], parts[-1]) if len(parts) > 1 else ([], buffer)

# ---------- text helpers ----------
def _snippet(text: Optional[str], n: int = 320) -> str:
    t = text or ""
    return (t[: n - 20] + "…") if len(t) > n else t

def build_context_from_hits(hits: List[Dict[str, Any]], max_chars: int = 4000) -> str:
    parts: List[str] = []
    for h in hits or []:
        head = h.get("title") or ""
        body = _snippet(h.get("content", "")) or ""
        title = f"[{head}]" if head else "[Excerpt]"
        parts.append(f"{title}\n{body}")
    return "\n\n---\n\n".join(parts)[:max_chars] if parts else ""

def build_history_from_chats(chat_hits, truncate_fn) -> List[Any]:
    msgs: List[Any] = []
    for h in chat_hits or []:
        q = truncate_fn(h.get("query") or "").strip()
        a = truncate_fn(h.get("answer") or "").strip()
        if q: msgs.append(HumanMessage(content=q))
        if a: msgs.append(AIMessage(content=a))
    return msgs

# ---------- agent preamble ----------
def make_agent_preamble(a: Agent, tool_keys: List[str], tool_desc: Dict[str, str], max_tools: int) -> str:
    lines = [f"You are **{a.name or 'Agent'}**."]
    if a.company:
        lines.append(f"You represent **{a.company.strip()}**.")
    if a.persona:
        lines.append("Persona:\n" + strip_tags(a.persona).strip())
    if a.role:
        lines.append("Role:\n" + strip_tags(a.role).strip())
    if a.prompt:
        lines.append("Instruction:\n" + strip_tags(a.prompt).strip())
    if tool_keys:
        tools_list = "\n".join(f"- {k}: {tool_desc.get(k, 'Tool available.')}" for k in tool_keys)
        lines.append(f"Available tools (model may call automatically; up to {max_tools}):\n{tools_list}")
    lines.append("Answer concisely. Prefer exact names and dates. If info is missing, say so briefly.")
    return "\n\n".join(lines)

# ---------- tool helpers ----------
def _tool_param_names(tool_impl) -> List[str]:
    try:
        if getattr(tool_impl, "args_schema", None):
            return list(tool_impl.args_schema.model_fields.keys())
    except Exception: pass
    try:
        if hasattr(tool_impl, "args") and isinstance(tool_impl.args, dict):
            return list(tool_impl.args.keys())
    except Exception: pass
    try:
        target = getattr(tool_impl, "invoke", tool_impl)
        sig = inspect.signature(target)
        return [p.name for p in sig.parameters.values()
                if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)
                and p.name not in ("self","args","kwargs")]
    except Exception:
        return []

def _coerce_tool_args(tool_impl, raw_input: Any) -> Tuple[Any, bool]:
    if isinstance(raw_input, dict): return raw_input, True
    if isinstance(raw_input, str) and raw_input.strip().startswith("{"):
        try:
            obj = json.loads(raw_input)
            if isinstance(obj, dict): return obj, True
        except Exception: pass
    params = _tool_param_names(tool_impl)
    return ({params[0]: raw_input}, True) if len(params) == 1 else ({"input": raw_input}, True)

async def run_tool(tool_impl: Any, input_payload: Any) -> str:
    """
    Generic tool runner for ANY tool. Returns a plain string.
    On error, returns: "[tool error] <message>"
    """
    try:
        args, is_kwargs = _coerce_tool_args(tool_impl, input_payload)
        t0 = time.monotonic()
        log.info("[tool] %s <- %s", getattr(tool_impl, "name", type(tool_impl).__name__), args)
        if hasattr(tool_impl, "ainvoke"):
            out = await tool_impl.ainvoke(args if is_kwargs else input_payload)
        elif hasattr(tool_impl, "invoke"):
            out = await asyncio.to_thread(tool_impl.invoke, args if is_kwargs else input_payload)
        elif inspect.iscoroutinefunction(tool_impl):
            out = await (tool_impl(**args) if is_kwargs else tool_impl(input_payload))
        else:
            out = await (asyncio.to_thread(tool_impl, **args) if is_kwargs else asyncio.to_thread(tool_impl, input_payload))

        # stringify robustly
        if isinstance(out, str):
            s = out
        else:
            try:
                s = json.dumps(out, ensure_ascii=False)
            except Exception:
                s = str(out)

        log.debug("[tool] ok in %.1fms", (time.monotonic()-t0)*1000)
        return s
    except Exception as e:
        log.exception("[tool] failed")
        return f"[tool error] {e}"
