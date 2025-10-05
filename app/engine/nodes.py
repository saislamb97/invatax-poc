from __future__ import annotations

import os, asyncio, logging, time
from typing import TypedDict, List, Dict, Any, Optional
from asgiref.sync import sync_to_async
from django.db import transaction

from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from agent.selectors import get_agent
from engine.tokens import truncate_string_to_token_limit, trim_messages_to_token_limit, get_token_limits
from engine.retrieve import search_knowledge, search_chats
from core.selectors import get_llm_config
from mcp.tools.choices import AGENT_TOOL_DESCRIPTIONS
from mcp.tools.agent import AGENT_TOOLS
from memory.models import Chat

from engine.utils import (
    extract_sentences,
    make_agent_preamble,
    build_context_from_hits,
    build_history_from_chats,
    run_tool,
)

log = logging.getLogger(__name__)

_cfg = get_llm_config()
OPENAI_MODEL     = (_cfg.text_model if _cfg else os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
llm = ChatOpenAI(model=OPENAI_MODEL)

class QAState(TypedDict, total=False):
    user_id: int
    agent_id: int | None
    bot_id: str | None
    visitor_id: str
    query: str

    # serializable tool selection
    tool_names: List[str]
    system_agent: str

    candidates: List[Dict[str, Any]]
    hits: List[Dict[str, Any]]
    chat_hits: List[Dict[str, Any]]
    context: str

    # kept for final generation (serializable only)
    __planner_sys__: str
    __planner_history__: List[Dict[str, str]]
    __planner_calls__: List[Dict[str, Any]]

    tool_successes: List[Dict[str, str]]   # [{"name":..., "output":...}]
    tool_errors: List[Dict[str, str]]      # [{"name":..., "reason":...}]
    tool_feedback_snippet: str             # human readable summary injected to model

    answer: str
    timings: Dict[str, float]

# ---------- profile / retrieve ----------
@sync_to_async
def _get_agent(agent_id):
    return get_agent(agent_id=agent_id)

async def n_agent_profile(state: QAState) -> QAState:
    agent_id = state.get("agent_id")
    a = await _get_agent(agent_id)
    if not a:
        state["tool_names"] = []
        state["system_agent"] = ""
        state["bot_id"] = None
        return state

    tool_keys = list(a.tools or [])

    state["bot_id"] = str(a.bot_id) if a.bot_id else None
    state["tool_names"] = tool_keys
    state["system_agent"] = make_agent_preamble(a, tool_keys, AGENT_TOOL_DESCRIPTIONS, max_tools=3)
    log.info("[agent] id=%s tools=%s", a.pk, tool_keys)
    return state

def n_embed(state: QAState) -> QAState:
    state["query"] = truncate_string_to_token_limit(state["query"] or "").strip()
    return state

async def n_retrieve(state: QAState) -> QAState:
    t0 = time.monotonic()

    # Run both ES + selector-backed functions in threads
    rows, chats = await asyncio.gather(
        sync_to_async(search_knowledge)(  # <- offload
            state["query"], state["user_id"], state.get("agent_id"),
            bot_id=state.get("bot_id")
        ),
        sync_to_async(search_chats)(       # <- offload
            state["query"], state["user_id"], state.get("agent_id"),
            visitor_id=state.get("visitor_id"), bot_id=state.get("bot_id")
        ),
    )

    state["candidates"] = rows
    state["hits"] = rows if rows else []
    state["chat_hits"] = chats
    log.info("[retrieve] knowledge=%d hits=%d chats=%d in %.1fms", len(rows or []), len(state["hits"]), len(chats or []), (time.monotonic()-t0)*1000)
    return state

def n_rerank(state: QAState) -> QAState:
    state["hits"] = (state.get("hits") or state.get("candidates") or [])
    return state

def n_assemble(state: QAState) -> QAState:
    state["context"] = build_context_from_hits(state.get("hits") or [], max_chars=4000)
    return state

# ---------- planner / executor / stream ----------
async def planner_node(state: QAState) -> QAState:
    sys = ((state.get("system_agent") or "") + "\n\n" if state.get("system_agent") else "") + (
        "You are a precise, helpful assistant.\n"
        "- If tools are useful, call them.\n"
        "- Only state an external action succeeded if a tool returned a NON-error result. "
        "If a tool fails or is unavailable, clearly explain the issue and ask for the minimal info or permission to proceed.\n"
        "- Prefer exact names, dates, short bullets.\n"
        f"# Retrieved knowledge\n{state.get('context') or '(none)'}"
    )
    history_msgs = build_history_from_chats(
        state.get("chat_hits", []),
        truncate_fn=truncate_string_to_token_limit,
    )
    msgs: List[Any] = [SystemMessage(content=sys), *history_msgs, HumanMessage(content=state["query"])]
    msgs = trim_messages_to_token_limit(msgs)

    tool_impls = [AGENT_TOOLS[n] for n in (state.get("tool_names") or []) if n in AGENT_TOOLS]
    lc_tools = [convert_to_openai_tool(t) for t in tool_impls]

    ai_msg = await llm.ainvoke(msgs, tools=lc_tools, tool_choice="auto")
    tool_calls = getattr(ai_msg, "tool_calls", []) or []
    log.info("[planner] tool_calls=%d", len(tool_calls))

    state["__planner_sys__"] = sys
    state["__planner_history__"] = [
        {"role": "human", "content": m.content} if isinstance(m, HumanMessage)
        else {"role": "ai", "content": m.content}
        for m in history_msgs
    ]
    state["__planner_calls__"] = tool_calls
    return state

async def executor_node(state: QAState) -> QAState:
    """
    Run ANY requested tools; inject both successes and failures so the model must reflect reality.
    - Success  -> [tool:<name>] <trimmed output>
    - Failure  -> [tool:<name>:error] <reason>
    Also store structured lists for UI/analytics and a compact human snippet for the model.
    """
    tool_calls = state.get("__planner_calls__") or []
    name_to_tool = {n: AGENT_TOOLS[n] for n in (state.get("tool_names") or []) if n in AGENT_TOOLS}

    successes: List[Dict[str, str]] = []
    errors:    List[Dict[str, str]] = []
    injected:  List[str] = []

    async def _run(call):
        name = (call.get("name") or "").strip()
        args = call.get("args") or {}
        impl = name_to_tool.get(name)
        if not impl:
            return name, None, "tool not enabled"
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

    # Build a compact, human-readable summary to force truthfulness
    # (model sees this and should not hallucinate success)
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
            # keep reason short
            reason = e["reason"]
            reason = reason if len(reason) <= 300 else reason[:280] + "…"
            parts.append(f"- {e['name']}: {reason}")
        parts.append("Explain the failure plainly and ask for the minimal next step (e.g., connect credentials or provide missing fields). Do not claim success.")

    state["injected_system_snippets"] = injected
    state["tool_successes"] = successes
    state["tool_errors"]    = errors
    state["tool_feedback_snippet"] = "\n".join(parts).strip() if parts else ""

    return state

async def stream_answer(state: QAState, on_sentence) -> QAState:
    sys = state.get("__planner_sys__") or ""
    history = state.get("__planner_history__") or []
    snippets = state.get("injected_system_snippets") or []
    feedback = (state.get("tool_feedback_snippet") or "").strip()

    messages: List[Any] = [SystemMessage(content=sys)]
    # Inject explicit tool feedback summary FIRST to steer the model
    if feedback:
        messages.append(SystemMessage(content=feedback))
    # Then raw per-tool snippets for grounding
    for sn in snippets:
        messages.append(SystemMessage(content=sn))
    # Replay short chat history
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
        if not content: continue
        full += content
        buf += content
        sents, buf = extract_sentences(buf)
        for s in sents:
            s = s.strip()
            if s: await on_sentence(s)
    if buf.strip():
        await on_sentence(buf.strip())
    state["answer"] = full or "I don’t have enough information to answer that."
    return state

# ---------- persist ----------
async def n_persist(state: QAState) -> QAState:
    cits: List[Dict[str, Any]] = []
    for h in (state.get("hits") or [])[:6]:
        cid = h.get("chunk_id") or h.get("id")
        scores = h.get("scores") or {}
        try:
            score = float(scores.get("rerank") or scores.get("hybrid") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        cits.append({
            "chunk_id": cid,
            "title": h.get("title"),
            "score": score
        })

    timings = dict(state.get("timings") or {})
    try:
        response_time_ms = int(timings.get("total_ms") or 0)
    except Exception:
        response_time_ms = 0

    meta = {
        "tools_called": [s.get("name") for s in (state.get("tool_successes") or [])] +
                        [e.get("name") for e in (state.get("tool_errors") or [])],
        "retrieved": len(state.get("hits") or []),
        "bot_id": state.get("bot_id") or "",
        "visitor_id": state.get("visitor_id") or "",
        "tool_errors": state.get("tool_errors") or [],
        # NEW:
        "response_time_ms": response_time_ms,
        "timings": timings,  # agent_profile_ms, embed_ms, retrieve_ms, rerank_ms, assemble_ms, planner_ms, executor_ms, generate_ms, persist_ms, total_ms
    }

    @sync_to_async
    def _write():
        with transaction.atomic():
            Chat.objects.create(
                user_id=state["user_id"],
                agent_id=state.get("agent_id"),
                visitor_id=state.get("visitor_id", "") or "",
                query=state.get("query", "") or "",
                answer=state.get("answer", "") or "",
                citations=cits,
                meta=meta,
            )
    await _write()
    return state
