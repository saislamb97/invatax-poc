# analysis/nodes.py
from __future__ import annotations

import os, asyncio, logging, time, textwrap
from typing import TypedDict, List, Dict, Any, Optional
from asgiref.sync import sync_to_async
from django.db import transaction
from elasticsearch.helpers import BulkIndexError  # <-- catch ES bulk failures

from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from core.selectors import get_llm_config
from engine.tokens import (
    truncate_string_to_token_limit,
    trim_messages_to_token_limit
)
from engine.utils import extract_sentences, build_context_from_hits as build_ctx_from_knowledge
from engine.retrieve import search_knowledge, search_chats

from agent.selectors import get_agent
from analysis.retrieve import search_history
from analysis.models import History

from mcp.tools.analysis import ANALYSIS_TOOLS
from mcp.tools.choices import ANALYSIS_TOOL_DESCRIPTIONS

log = logging.getLogger(__name__)

# ------------------ Config ------------------
_cfg = get_llm_config()
OPENAI_MODEL  = (_cfg.text_model if _cfg else os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
llm = ChatOpenAI(model=OPENAI_MODEL)

# ------------------ State ------------------
class QAState(TypedDict, total=False):
    user_id: int
    session_id: int | None
    bot_ids: List[str]
    query: str

    agents: List[Dict[str, Any]]          # [{bot_id, agent_id, name, company}]
    tool_names: List[str]

    ctx_knowledge: Dict[str, List[Dict[str, Any]]]   # bot_id -> knowledge hits
    ctx_chats:     Dict[str, List[Dict[str, Any]]]   # bot_id -> chat hits
    context: str

    hist_rows: List[Dict[str, Any]]

    __planner_sys__: str
    __planner_history__: List[Dict[str, str]]
    __planner_calls__: List[Dict[str, Any]]

    tool_successes: List[Dict[str, str]]
    tool_errors: List[Dict[str, str]]
    tool_feedback_snippet: str

    answer: str
    timings: Dict[str, float]

# ------------------ Helpers ------------------
BASE_SYSTEM = (
    "You are a precise analytics assistant.\n"
    "- Use retrieved **knowledge & chat snippets** as factual context.\n"
    "- Use the **analysis tools** to compute counts, trends, and top categories.\n"
    "- If data is insufficient, say so briefly and ask for the smallest missing parameter (e.g., timeframe).\n"
    "- Prefer exact numbers, compact bullets, and short tables.\n"
    "- Do not claim an external action succeeded unless a tool returned a non-error result."
)

def _snippet(txt: Optional[str], n=320) -> str:
    s = (txt or "").strip()
    return (s[: n - 1] + "…") if len(s) > n else s

def _build_history_messages(rows: List[Dict[str, Any]]) -> List[Any]:
    msgs: List[Any] = []
    for r in rows or []:
        q = truncate_string_to_token_limit(r.get("question") or "").strip()
        a = truncate_string_to_token_limit(r.get("answer")   or "").strip()
        if q: msgs.append(HumanMessage(content=q))
        if a: msgs.append(AIMessage(content=a))
    return msgs

def _format_agent_header(a: Dict[str, Any]) -> str:
    name = a.get("name") or "Agent"
    company = a.get("company")
    bot_id = a.get("bot_id")
    parts = [f"### {name}"]
    if company: parts.append(f"- Company: {company}")
    parts.append(f"- bot_id: {bot_id}")
    return "\n".join(parts)

def _format_chat_snippets(snips: List[Dict[str, Any]]) -> str:
    blocks = []
    for h in snips or []:
        ts = h.get("created_at") or ""
        q  = _snippet(h.get("query")  or "", 440)
        a  = _snippet(h.get("answer") or "", 440)
        blocks.append(f"[{ts}]\nQ: {q}\nA: {a}")
    return "\n\n".join(blocks) if blocks else "(none)"

def _format_context(
    agents: List[Dict[str, Any]],
    ctx_knowledge: Dict[str, List[Dict[str, Any]]],
    ctx_chats: Dict[str, List[Dict[str, Any]]],
    max_chars: int = 8000,
) -> str:
    sections: List[str] = ["# Context"]

    if not agents:
        kn = (ctx_knowledge.get("") or []) + sum(ctx_knowledge.values(), [])  # flatten
        ch = (ctx_chats.get("") or []) + sum(ctx_chats.values(), [])
        kn_block = build_ctx_from_knowledge(kn, max_chars=3000) or "(none)"
        ch_block = _format_chat_snippets(ch)
        sections += [
            "## Knowledge (global)", kn_block,
            "## Recent chats (global)", ch_block
        ]
    else:
        for a in agents:
            bid = a.get("bot_id") or ""
            sections.append(_format_agent_header(a))
            kn = ctx_knowledge.get(bid) or []
            sections += ["#### Knowledge", build_ctx_from_knowledge(kn, max_chars=1500) or "(none)"]
            ch = ctx_chats.get(bid) or []
            sections += ["#### Recent Chats", _format_chat_snippets(ch)]

    text = "\n\n".join(sections).strip()
    return text[:max_chars] if len(text) > max_chars else text

def _catalog_block(title: str, keys: List[str], desc_map: Dict[str, str]) -> str:
    lines = [f"## {title}"]
    if not keys:
        lines.append("(none)")
    else:
        for k in keys:
            d = (desc_map.get(k) or "Tool available.").strip()
            lines.append(f"- {k}: {d}")
    return "\n".join(lines)

def _make_system(state: QAState, tool_keys: List[str]) -> str:
    ids_block = textwrap.dedent(f"""
    # Identifiers
    - user_id: {state.get('user_id')}
    - session_id: {state.get('session_id')}
    - agent_bot_ids: {', '.join(state.get('bot_ids') or []) or '(all)'}
    """).strip()

    tools_block = _catalog_block("Enabled Analysis Tools", tool_keys, ANALYSIS_TOOL_DESCRIPTIONS)

    guidance = (
        "## Guidance\n"
        "- Use `analytic_counts` for totals/visitors/bot breakdown, "
        "`analytic_messages_per_day` for trends, and "
        "`analytic_top_question_kinds` for categories.\n"
        "- Pass `user_id` and relevant `agent_bot_ids` (can be empty for all). "
        "Include a reasonable `days` when helpful (e.g., 7 or 30).\n"
        "- If no data, say so briefly and suggest the smallest next step."
    )

    return "\n\n".join([BASE_SYSTEM, ids_block, tools_block, guidance, state.get("context") or "# Context\n(none)"])

# ------------------ Nodes ------------------
def n_setup(state: QAState) -> QAState:
    state["tool_names"] = list(ANALYSIS_TOOLS.keys())
    state["agents"] = []
    state["ctx_knowledge"] = {}
    state["ctx_chats"] = {}
    state["hist_rows"] = []
    state["timings"] = {}
    log.info("[analysis:setup] tools=%s", state["tool_names"])
    return state

def n_embed(state: QAState) -> QAState:
    state["query"] = truncate_string_to_token_limit(state["query"] or "").strip()
    return state

async def n_collect_agents(state: QAState) -> QAState:
    """Resolve agent profiles by bot_id safely (async wrapper over sync ORM)."""
    t0 = time.monotonic()
    bids = state.get("bot_ids") or []

    async def fetch(bid: str):
        try:
            return await sync_to_async(get_agent)(bot_id=bid)
        except Exception:
            return None

    agents = await asyncio.gather(*(fetch(b) for b in bids)) if bids else []
    profiles: List[Dict[str, Any]] = []
    for bid, a in zip(bids, agents):
        if not a:
            log.warning("[analysis:agents] bot_id=%s not found or inactive", bid)
            continue
        profiles.append({
            "bot_id": str(a.bot_id),
            "agent_id": a.pk,
            "name": a.name,
            "company": a.company,
        })
    state["agents"] = profiles
    log.info("[analysis:agents] resolved=%d in %.1fms", len(profiles), (time.monotonic()-t0)*1000)
    return state

def n_retrieve_history(state: QAState) -> QAState:
    """Fetch analysis-session History (for message history only)."""
    t0 = time.monotonic()
    rows = search_history(
        user_id=state["user_id"],
        session_id=state.get("session_id"),
        query=state.get("query")
    )
    state["hist_rows"] = rows or []
    log.info("[analysis:history] rows=%d in %.1fms", len(rows or []), (time.monotonic()-t0)*1000)
    return state

def n_retrieve_context(state: QAState) -> QAState:
    """Build per-agent context: knowledge + chat snippets via engine retriever."""
    t0 = time.monotonic()
    ctx_knowledge: Dict[str, List[Dict[str, Any]]] = {}
    ctx_chats: Dict[str, List[Dict[str, Any]]] = {}
    agents = state.get("agents") or []

    if not agents:
        kn = search_knowledge(state["query"], state["user_id"], agent_id=None, bot_id=None)
        ch = search_chats(state["query"], state["user_id"], agent_id=None, visitor_id=None, bot_id=None)
        ctx_knowledge[""] = kn or []
        ctx_chats[""] = ch or []
    else:
        for a in agents:
            bid = a["bot_id"]
            aid = a["agent_id"]
            kn = search_knowledge(state["query"], state["user_id"], agent_id=aid, bot_id=bid)
            ch = search_chats(state["query"], state["user_id"], agent_id=aid, visitor_id=None, bot_id=bid)
            ctx_knowledge[bid] = kn or []
            ctx_chats[bid] = ch or []

    state["ctx_knowledge"] = ctx_knowledge
    state["ctx_chats"] = ctx_chats
    log.info(
        "[analysis:context] agents=%d knowledge=%d chats=%d in %.1fms",
        len(agents),
        sum(len(v) for v in ctx_knowledge.values()),
        sum(len(v) for v in ctx_chats.values()),
        (time.monotonic()-t0)*1000
    )
    return state

def n_assemble_context(state: QAState) -> QAState:
    state["context"] = _format_context(state.get("agents") or [], state["ctx_knowledge"] or {}, state["ctx_chats"] or {})
    return state

# ---------- planner / executor / stream ----------
async def planner_node(state: QAState) -> QAState:
    tool_keys = state.get("tool_names") or []
    sys = _make_system(state, tool_keys)

    hist_msgs = _build_history_messages(state.get("hist_rows") or [])
    msgs: List[Any] = [SystemMessage(content=sys), *hist_msgs, HumanMessage(content=state["query"])]
    msgs = trim_messages_to_token_limit(msgs, reserved_tokens=1024)

    tool_impls = [ANALYSIS_TOOLS[n] for n in tool_keys if n in ANALYSIS_TOOLS]
    lc_tools = [convert_to_openai_tool(t) for t in tool_impls]

    ai_msg = await llm.ainvoke(msgs, tools=lc_tools, tool_choice="auto")
    tool_calls = getattr(ai_msg, "tool_calls", []) or []
    log.info("[analysis:planner] tool_calls=%d", len(tool_calls))

    state["__planner_sys__"] = sys
    state["__planner_history__"] = [
        {"role": "human", "content": m.content} if isinstance(m, HumanMessage)
        else {"role": "ai", "content": m.content}
        for m in hist_msgs
    ]
    state["__planner_calls__"] = tool_calls
    return state

async def executor_node(state: QAState) -> QAState:
    tool_calls = state.get("__planner_calls__") or []
    name_to_tool = {n: ANALYSIS_TOOLS[n] for n in (state.get("tool_names") or []) if n in ANALYSIS_TOOLS}

    successes: List[Dict[str, str]] = []
    errors:    List[Dict[str, str]] = []
    injected:  List[str] = []

    async def _run(call):
        name = (call.get("name") or "").strip()
        args = call.get("args") or {}
        impl = name_to_tool.get(name)
        if not impl:
            return name, None, "tool not enabled"
        from engine.utils import run_tool
        out = await run_tool(impl, args)
        if isinstance(out, str) and out.startswith("[tool error]"):
            return name, None, out[len("[tool error] "):].strip()
        return name, out, None

    if tool_calls:
        results = await asyncio.gather(*(_run(c) for c in tool_calls))
        for name, ok, err in results:
            if err is not None:
                errors.append({"name": name, "reason": err})
                injected.append(f"[tool:{name}:error] {err}")
            else:
                txt = ok if isinstance(ok, str) else (ok or "")
                trimmed = txt if len(txt) <= 1200 else txt[:1180] + "…"
                successes.append({"name": name, "output": trimmed})
                injected.append(f"[tool:{name}] {trimmed}")

    parts: List[str] = []
    if successes:
        parts.append("Tool results:")
        for s in successes:
            parts.append(f"- {s['name']}: ok")
    if errors:
        if not parts:
            parts.append("Tool attempts:")
        parts.append("Failures encountered:")
        for e in errors:
            reason = e["reason"]
            reason = reason if len(reason) <= 300 else reason[:280] + "…"
            parts.append(f"- {e['name']}: {reason}")
        parts.append("Explain the failure plainly and ask for the minimal next step (e.g., connect data sources or provide missing parameters). Do not claim success.")

    state["injected_system_snippets"] = injected
    state["tool_successes"] = successes
    state["tool_errors"]    = errors
    state["tool_feedback_snippet"] = "\n".join(parts).strip() if parts else ""
    return state

async def stream_answer(state: QAState, on_sentence) -> QAState:
    sys = state.get("__planner_sys__") or BASE_SYSTEM
    history = state.get("__planner_history__") or []
    snippets = state.get("injected_system_snippets") or []
    feedback = (state.get("tool_feedback_snippet") or "").strip()

    messages: List[Any] = [SystemMessage(content=sys)]
    if feedback:
        messages.append(SystemMessage(content=feedback))
    for sn in snippets:
        messages.append(SystemMessage(content=sn))
    for h in history:
        role, content = h.get("role"), h.get("content", "")
        if role == "human":
            messages.append(HumanMessage(content=content))
        else:
            messages.append(SystemMessage(content=content))
    messages.append(HumanMessage(content=state["query"]))

    full, buf = "", ""
    async for chunk in llm.astream(messages, tools=[], tool_choice="none"):
        content = getattr(chunk, "content", "") or ""
        if not content:
            continue
        full += content
        buf += content
        sents, buf = extract_sentences(buf)
        for s in sents:
            s = s.strip()
            if s:
                await on_sentence(s)
    if buf.strip():
        await on_sentence(buf.strip())
    state["answer"] = full or "I don’t have enough information to answer that."
    return state

# ---------- persist ----------
async def n_persist(state: QAState) -> QAState:
    # Collect citations from chats + knowledge
    citations: List[Dict[str, Any]] = []

    for ch in sum((state.get("ctx_chats") or {}).values(), []):
        citations.append({
            "bot_id": str(ch.get("bot_id") or ""),
            "visitor_id": str(ch.get("visitor_id") or ""),
            "score": float(ch.get("score") or 0.0),
            "source": "chat",
        })

    for kn in sum((state.get("ctx_knowledge") or {}).values(), []):
        citations.append({
            "bot_id": str(kn.get("bot_id") or ""),
            "visitor_id": str(kn.get("visitor_id") or ""),
            "score": float(kn.get("score") or 0.0),
            "source": "knowledge",
        })

    # Deduplicate citations (bot_id, visitor_id, score, source)
    seen = set()
    deduped: List[Dict[str, Any]] = []
    for c in citations:
        key = (c["bot_id"], c["visitor_id"], round(c["score"], 3), c["source"])
        if key not in seen:
            seen.add(key)
            deduped.append(c)
    citations = deduped[:50]  # cap to avoid huge docs

    # Counts summary
    counts = {
        "knowledge": sum(len(v) for v in (state.get("ctx_knowledge") or {}).values()),
        "chats":     sum(len(v) for v in (state.get("ctx_chats") or {}).values()),
    }

    # Collect all visitor_ids seen in chats
    visitor_ids = sorted({
        str(ch.get("visitor_id")) for ch in sum((state.get("ctx_chats") or {}).values(), [])
        if ch.get("visitor_id")
    })

    # Timings (may be absent if caller didn't record them)
    timings = dict(state.get("timings") or {})
    try:
        response_time_ms = int(timings.get("total_ms") or 0)
    except Exception:
        response_time_ms = 0

    # Enriched meta
    meta = {
        "tools_called": [s.get("name") for s in (state.get("tool_successes") or [])]
                         + [e.get("name") for e in (state.get("tool_errors") or [])],
        "retrieved_counts": counts,
        "retrieved_total": int(counts["knowledge"]) + int(counts["chats"]),
        "bot_ids": sorted(set(state.get("bot_ids") or [])),
        "visitor_ids": visitor_ids,
        "tool_errors": state.get("tool_errors") or [],
        # NEW: response time + per-stage timings
        "response_time_ms": response_time_ms,
        "timings": timings,  # e.g., embed_ms, retrieve_context_ms, planner_ms, executor_ms, generate_ms, persist_ms, total_ms
    }

    @sync_to_async
    def _write():
        try:
            sid = state.get("session_id")
            if not sid:
                raise ValueError("session_id is required to persist History.")
            with transaction.atomic():
                History.objects.create(
                    session_id=sid,
                    user_id=state["user_id"],
                    question=state.get("query", "") or "",
                    answer=state.get("answer", "") or "",
                    citations=citations,
                    meta=meta,
                )
        except BulkIndexError as e:
            first = e.errors[0] if getattr(e, "errors", None) else {}
            log.error("[analysis:persist] ES bulk index failed: %s", first)
        except Exception:
            log.exception("[analysis:persist] DB/ES persist failed (non-fatal)")

    await _write()
    return state
