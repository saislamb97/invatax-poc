# engine/nodes.py
from __future__ import annotations

import os
import json
import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TypedDict, List, Dict, Any, Optional, Tuple, Literal, NotRequired

from asgiref.sync import sync_to_async
from django.db import transaction

from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, BaseMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

# --- project imports ---
from agent.selectors import get_agent
from engine.tokens import (
    truncate_string_to_token_limit,
    trim_messages_to_token_limit,
    get_token_limits,
    count_tokens,
)
from engine.retrieve import search_knowledge, search_chats
from core.selectors import get_llm_config
from engine.choices import AGENT_TOOL_DESCRIPTIONS
from engine.tools import AGENT_TOOLS
from engine.classify import ALLOWED_QUESTION_TYPES, extract_question_types, extract_sentences, strip_and_split_streaming
from memory.models import Chat
from engine.utils import (
    make_agent_preamble,
    build_context_from_hits,
    build_history_from_chats,
    run_tool,
)

log = logging.getLogger(__name__)

# ==========================================================
# Settings / constants
# ==========================================================
@dataclass(frozen=True)
class Settings:
    tool_timeout_s: int = 20               # seconds for a single tool RPC call
    max_tool_calls: int = 5                # planner cap
    max_tool_injections: int = 3           # small summary list; raw blocks are injected fully
    assembly_reserved_tokens: int = 3000   # budget reserved for model output
    poll_timeout_s: int = 120              # terminal wait overall cap per tool (long-running)
    poll_interval_s: float = 1.0           # polling interval when status == pending
    protect_prefixes: Tuple[str, ...] = ("[tool:raw", "[tool:errors]", "[require:classify]")  # ⬅️ add this
    terminal_states: Tuple[str, ...] = ("succeeded", "failed", "error", "done")

S = Settings()

# ==========================================================
# LLM setup
# ==========================================================
_cfg = get_llm_config()
OPENAI_MODEL = _cfg.text_model if _cfg else os.getenv("OPENAI_MODEL", "gpt-4o-mini")
llm = ChatOpenAI(model=OPENAI_MODEL)

QuestionType = Literal["Tax_Filing", "Tax_Refund", "Tax_Compliance", "General_Other"]

# ==========================================================
# Shared State definition (must match engine/rag.py)
# ==========================================================
class QAState(TypedDict, total=False):
    agent_id: int | None
    visitor_id: str
    query: str

    tool_names: List[str]
    system_agent: str

    candidates: List[Dict[str, Any]]
    hits: List[Dict[str, Any]]
    chat_hits: List[Dict[str, Any]]
    context: str

    __planner_msgs__: List[Dict[str, str]]
    __planner_calls__: List[Dict[str, Any]]

    tool_outputs: List[str]     # list of [tool:raw ...] blocks (full, untruncated)
    tool_feedbacks: str         # short human-readable tool summary
    tool_successes: List[Dict[str, str]]
    tool_errors: List[Dict[str, str]]

    answer: str
    timings: Dict[str, float]

    # ✅ Classification (now explicitly part of the state)
    question_type: NotRequired[List[QuestionType]]

    # Optional extra metadata to merge into Chat.meta
    meta_extra: NotRequired[Dict[str, Any]]


# ==========================================================
# Helpers
# ==========================================================
def _fallback_system_prompt(state: QAState) -> str:
    """Build a safe, minimal system prompt when we don't have planner msgs."""
    sys_agent = (state.get("system_agent") or "").strip()
    guidance = (
        "You are a precise, helpful assistant.\n"
        "- If tools are useful, call them.\n"
        "- Only confirm external actions when tools succeed.\n"
        "- Prefer concise factual answers with exact names and dates.\n"
        "When you see blocks like [tool:raw name=...]<<<...>>> treat them as authoritative facts. "
        "Prefer them over retrieved context if there's any conflict."
    )
    context = f"# Retrieved knowledge\n{state.get('context') or '(none)'}"
    parts = [p for p in (sys_agent, guidance, context) if p]
    out = "\n\n".join(parts)
    log.debug("[fallback_system_prompt] len=%d preview=%.120r", len(out), out[:120])
    return out


@sync_to_async
def _get_agent(agent_id: int):
    return get_agent(agent_id=agent_id)


def _toksum(msgs: List[BaseMessage]) -> int:
    return sum(count_tokens(m) for m in msgs)


def _preview(label: str, content: str, n: int = 160) -> str:
    if not content:
        return f"{label}: (empty)"
    if len(content) <= n:
        return f"{label}: {content}"
    return f"{label}: {content[: n//2]} … {content[-(n//2):]}"


def _elapsed_ms(t0: float) -> float:
    return (time.monotonic() - t0) * 1000.0


def safe_json(obj: Any) -> str:
    """Best-effort deterministic JSON for logging/injection."""
    if isinstance(obj, str):
        return obj
    try:
        return json.dumps(obj, ensure_ascii=False, sort_keys=True)
    except Exception:
        try:
            return json.dumps(str(obj), ensure_ascii=False)
        except Exception:
            return "<unserializable>"


# ==========================================================
# Protection-aware prompt assembly (no truncation of tool blocks)
# ==========================================================
def _assemble_messages_with_protection(
    base_messages: List[BaseMessage],
    tool_summaries: Optional[str],
    tool_blocks: List[str],
    reserved_tokens: int = S.assembly_reserved_tokens,
) -> List[BaseMessage]:
    """
    Assemble the final message list while guaranteeing that any message with
    content starting with protect_prefixes is never trimmed. We trim *other*
    content (older history/context) to fit token limits.

    NOTE: Protect the MOST-RECENT HumanMessage (the user query), not simply the
    last message after adding tool blocks (bug-prone).
    """
    limits = get_token_limits()
    allowed_total = max(1024, limits.token_limit - reserved_tokens)

    messages: List[BaseMessage] = list(base_messages)

    # Optional brief tool summary
    if tool_summaries:
        messages.append(SystemMessage(content=str(tool_summaries)))

    # Inject full tool raw blocks (protected by prefix)
    for block in tool_blocks or []:
        if not any(block.startswith(p) for p in S.protect_prefixes):
            block = f"[tool:raw]<<<\n{block}\n>>>"
        messages.append(SystemMessage(content=block))

    total_before = _toksum(messages)
    log.info("[assembly] tokens_before=%d allowed_total=%d reserved=%d", total_before, allowed_total, reserved_tokens)
    if total_before <= allowed_total:
        return messages

    # Determine protected indices:
    # 1) All messages starting with protect prefixes.
    protected_idx = {
        i
        for i, m in enumerate(messages)
        if isinstance(getattr(m, "content", ""), str)
        and any(str(m.content).startswith(p) for p in S.protect_prefixes)
    }
    # 2) The most recent HumanMessage (user query)
    last_human_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage):
            last_human_idx = i
            break
    if last_human_idx >= 0:
        protected_idx.add(last_human_idx)

    # Oldest-first dropping of NON-protected messages
    drop_candidates = [i for i in range(len(messages)) if i not in protected_idx]
    dropped: List[Tuple[int, str, int]] = []

    while _toksum(messages) > allowed_total and drop_candidates:
        i = drop_candidates.pop(0)
        msg = messages[i]
        dropped.append((i, msg.__class__.__name__, count_tokens(msg)))
        messages[i] = None

    messages = [m for m in messages if m is not None]

    if dropped:
        log.warning(
            "[assembly] over budget; dropped %d messages; details=%s",
            len(dropped),
            ", ".join(f"{k}@{i}:{t}" for i, k, t in dropped),
        )
    log.info("[assembly] tokens_after=%d", _toksum(messages))
    return messages


# ==========================================================
# Tool polling helper (terminal wait)
# ==========================================================
async def wait_for_tool_completion(
    impl,
    initial_args: Dict[str, Any],
    *,
    timeout_s: int = S.poll_timeout_s,
    poll_interval_s: float = S.poll_interval_s,
    status_tool=None,
    make_status_args=None,
) -> Any:
    """
    Run a tool and block until it reaches a terminal state.

    Contract:
      - If first call returns {"status": "pending", "job_id": "..."}:
          * Poll `status_tool` if provided, else re-invoke `impl` with
            args = make_status_args(job_id) or {"job_id": job_id, "check": True"}
      - Return final payload (success or failure). Exceptions propagate.
    """
    t0 = time.monotonic()

    def expired() -> bool:
        return (time.monotonic() - t0) >= timeout_s

    # First invocation
    result = await run_tool(impl, initial_args)
    log.debug("[tool] first_result=%s", _preview("first", safe_json(result)))

    if not isinstance(result, dict) or "status" not in result:
        return result

    status = str(result.get("status") or "").lower()
    job_id = result.get("job_id")

    if status in S.terminal_states:
        return result

    if status != "pending" or not job_id:
        return result

    # Poll
    while True:
        if expired():
            raise asyncio.TimeoutError(f"tool job {job_id} timed out after {timeout_s}s")

        await asyncio.sleep(poll_interval_s)

        if status_tool is not None:
            check_impl = status_tool
            check_args = {"job_id": job_id}
        else:
            check_impl = impl
            check_args = make_status_args(job_id) if callable(make_status_args) else {"job_id": job_id, "check": True}

        try:
            result = await run_tool(check_impl, check_args)
        except Exception as e:
            return {"status": "failed", "job_id": job_id, "error": f"{e!s}"}

        if not isinstance(result, dict) or "status" not in result:
            return result

        status = str(result.get("status") or "").lower()
        log.debug("[tool] poll job_id=%s status=%s", job_id, status)
        if status in S.terminal_states:
            return result


# ==========================================================
# 1️⃣ Agent + Retrieval Phase
# ==========================================================
async def n_prepare_agent(state: QAState) -> QAState:
    """Prepare the agent, load its tools, and clean up the query text."""
    t0 = time.monotonic()
    agent_id = state.get("agent_id")
    a = await _get_agent(agent_id)

    if not a:
        state["tool_names"] = []
        state["system_agent"] = ""
        log.warning("[agent] not found id=%s", agent_id)
        return state

    tool_keys = list(a.tools or [])
    preamble = make_agent_preamble(a, tool_keys, AGENT_TOOL_DESCRIPTIONS, max_tools=3)

    raw_query = state.get("query") or ""
    state["query"] = truncate_string_to_token_limit(raw_query).strip()
    state["tool_names"] = tool_keys
    state["system_agent"] = preamble

    log.info(
        "[agent] id=%s tools=%s query_len=%d in %.1fms",
        a.pk, tool_keys, len(state["query"]), _elapsed_ms(t0)
    )
    log.debug(_preview("[agent] system_agent", preamble))
    return state


async def n_retrieve_context(state: QAState) -> QAState:
    """Retrieve relevant knowledge & chat history, normalize hits, and build context."""
    t0 = time.monotonic()
    query = state.get("query", "")
    agent_id = state.get("agent_id")
    visitor_id = state.get("visitor_id")

    know_fut = sync_to_async(search_knowledge)(query, agent_id)
    chat_fut = sync_to_async(search_chats)(query, visitor_id=visitor_id)

    rows, chats = [], []
    try:
        rows, chats = await asyncio.wait_for(asyncio.gather(know_fut, chat_fut), timeout=15)
    except Exception:
        for fut in (know_fut, chat_fut):
            try:
                if hasattr(fut, "done") and not fut.done():
                    fut.cancel()
            except Exception:
                pass
        log.exception("[retrieve_context] retrieval failed; proceeding with empty results")

    hits = rows or []
    context = build_context_from_hits(hits, max_chars=4000)

    state.update({
        "candidates": rows or [],
        "hits": hits,
        "chat_hits": chats or [],
        "context": context or "",
    })

    log.info(
        "[retrieve_context] agent=%s knowledge=%d chats=%d context_len=%d in %.1fms",
        agent_id, len(rows or []), len(chats or []), len(context or ""), _elapsed_ms(t0)
    )
    log.debug(_preview("[retrieve_context] context", context))
    return state


# ==========================================================
# 2️⃣ Planner / Executor / Stream Phase
# ==========================================================
async def planner_node(state: QAState) -> QAState:
    """
    Build the planner prompt with system instructions, history, context,
    and the current user query, then let the model decide which tools to invoke.
    """
    tools = state.get("tool_names") or []
    query = (state.get("query") or "").strip()

    sys = (
        (state.get("system_agent") or "").strip()
        + "\n\nYou are a precise, helpful assistant.\n"
          "- If tools are useful, call them.\n"
          "- Only confirm external actions when tools succeed.\n"
          "- Prefer concise factual answers with exact names and dates.\n"
          "When you see blocks like [tool:raw name=...]<<<...>>> treat them as authoritative facts. "
          "Prefer them over retrieved context if there's any conflict.\n"
        f"# Retrieved knowledge\n{state.get('context') or '(none)'}"
    )

    history_msgs = build_history_from_chats(
        state.get("chat_hits", []),
        truncate_fn=truncate_string_to_token_limit
    )

    # Include current user query
    msgs: List[Any] = [SystemMessage(content=sys), *history_msgs, HumanMessage(content=query)]

    # Light trim (we'll do protection-aware assembly later)
    msgs = trim_messages_to_token_limit(msgs)

    # Build tool schemas for enabled tools
    tool_impls = []
    for n in tools:
        impl = AGENT_TOOLS.get(n)
        if impl is None:
            log.warning("[planner] tool %s referenced by agent but not implemented", n)
            continue
        tool_impls.append(impl)

    try:
        lc_tools = [convert_to_openai_tool(t) for t in tool_impls]
    except Exception:
        # If any conversion blows up, log and fallback to no tools (fail-soft)
        log.exception("[planner] convert_to_openai_tool failed")
        lc_tools = []

    use_tools = bool(lc_tools)
    log.info(
        "[planner] tools_configured=%d tools_schemas=%d use_tools=%s query_len=%d",
        len(tools), len(lc_tools), use_tools, len(query)
    )

    try:
        if use_tools:
            ai_msg = await llm.ainvoke(msgs, tools=lc_tools, tool_choice="auto")
        else:
            ai_msg = await llm.ainvoke(msgs)
    except Exception as e:
        log.exception("[planner] failed")
        state["__planner_msgs__"] = msgs
        state["__planner_calls__"] = []
        state.setdefault("errors", []).append({"planner": str(e)})
        return state

    # LangChain returns .tool_calls for OpenAI tool calling
    tool_calls = (getattr(ai_msg, "tool_calls", []) or [])[: S.max_tool_calls]
    log.info("[planner] tool_calls=%d", len(tool_calls))
    if tool_calls:
        for i, c in enumerate(tool_calls):
            log.debug("[planner] call[%d] name=%s args=%s", i, c.get("name"), safe_json(c.get("args")))
    else:
        log.debug("[planner] no tool calls; ai_msg.content=%r", getattr(ai_msg, "content", ""))

    state["__planner_msgs__"] = msgs
    state["__planner_calls__"] = tool_calls
    return state


async def executor_node(state: QAState) -> QAState:
    """
    Execute all tool calls returned by the planner.
    Block until each tool reaches a terminal state and keep full outputs (no truncation).
    """
    tool_calls = state.get("__planner_calls__") or []
    name_to_tool = {n: AGENT_TOOLS[n] for n in (state.get("tool_names") or []) if n in AGENT_TOOLS}

    successes: List[Dict[str, str]] = []
    errors: List[Dict[str, str]] = []

    async def _execute_blocking(call: Dict[str, Any]) -> Tuple[str, Optional[str], Optional[str]]:
        name = (call.get("name") or "").strip()
        args = call.get("args") or {}
        impl = name_to_tool.get(name)
        if not impl:
            return name, None, "tool not enabled"

        try:
            out = await asyncio.wait_for(
                wait_for_tool_completion(
                    impl,
                    args,
                    timeout_s=max(S.tool_timeout_s, S.poll_timeout_s),
                ),
                timeout=max(S.tool_timeout_s, S.poll_timeout_s + 10),
            )
        except asyncio.CancelledError:
            log.warning("[executor] cancelled name=%s", name)
            return name, None, "cancelled"
        except asyncio.TimeoutError:
            return name, None, f"timeout after {max(S.tool_timeout_s, S.poll_timeout_s)}s"
        except Exception as e:
            return name, None, f"exception: {e!s}"

        txt = safe_json(out)
        return name, txt, None

    if tool_calls:
        results = await asyncio.gather(*(_execute_blocking(c) for c in tool_calls), return_exceptions=False)
        for name, ok, err in results:
            if err:
                errors.append({"name": name, "reason": err})
            else:
                successes.append({"name": name, "output": ok})

    # Build feedback and raw injections (NO truncation)
    parts: List[str] = []
    injections: List[str] = []

    if successes:
        parts.append("Tool results:")
        parts.extend(f"- {s['name']}: ok" for s in successes[: S.max_tool_injections])
        injections.extend(
            f"[tool:raw name={s['name']}]<<<\n{s['output']}\n>>>"
            for s in successes
        )

    if errors:
        if not parts:
            parts.append("Tool attempts:")
        parts.append("Failures encountered:")
        parts.extend(f"- {e['name']}: {e['reason']}" for e in errors)
        injections.append(
            "[tool:errors]<<<\n" +
            "\n".join(f"- {e['name']}: {e['reason']}" for e in errors) +
            "\n>>>"
        )
        parts.append("Explain the failure clearly; don't claim success.")

    state["tool_outputs"] = injections              # full, raw, untruncated
    state["tool_feedbacks"] = "\n".join(parts) if parts else ""
    state["tool_successes"] = successes
    state["tool_errors"] = errors

    log.info("[executor] successes=%d errors=%d", len(successes), len(errors))
    for s in successes:
        log.debug(_preview(f"[executor] {s['name']} output", s["output"], n=200))
    for e in errors:
        log.warning("[executor] error name=%s reason=%s", e["name"], e["reason"])

    return state


# ==========================================================
# 3️⃣ Streaming Generation
# ==========================================================
async def stream_answer(state: QAState, on_sentence) -> QAState:
    """
    Stream final answer generation, injecting tool feedback/context.
    Ensures any trailing [[CLASSIFY]] JSON never leaks to the user stream.
    """
    base_messages = list(state.get("__planner_msgs__") or [])
    if not base_messages:
        sys = _fallback_system_prompt(state)
        base_messages = [SystemMessage(content=sys)]
    else:
        log.info("[stream] base_messages count=%d tokens=%d", len(base_messages), _toksum(base_messages))

    tfb = (state.get("tool_feedbacks") or "").strip()
    tool_blocks = list(state.get("tool_outputs") or [])

    # NEW: hard-require a classification line at the very end of the model output.
    # Marked with a protected prefix so assembly will never drop it.
    classify_instruction = (
        "[require:classify]<<<\n"
        "### Classification\n"
        "At the very end of your message, append exactly one line in this format:\n"
        '[[CLASSIFY]] {"question_type": ["Tax_Filing" | "Tax_Refund" | "Tax_Compliance" | "General_Other"]}\n'
        "- Include one or more labels as an array. If unsure, include \"General_Other\".\n"
        "- Do not add any other text after this JSON line.\n"
        ">>>"
    )
    # Append as a SystemMessage so it’s the last instruction the model sees.
    base_messages.append(SystemMessage(content=classify_instruction))

    final_messages = _assemble_messages_with_protection(
        base_messages=base_messages,
        tool_summaries=tfb,
        tool_blocks=tool_blocks,
        reserved_tokens=S.assembly_reserved_tokens,
    )

    log.info("[stream] final_messages count=%d tokens=%d", len(final_messages), _toksum(final_messages))
    for i, m in enumerate(final_messages):
        c = getattr(m, "content", "")
        log.debug("[stream] msg[%02d] %s tok=%d %s", i, m.__class__.__name__, count_tokens(m), _preview("content", c, 180))

    full_raw, buf = "", ""
    carry_partial: Optional[str] = None
    collected_types: Optional[List[str]] = None
    raw_cls: Optional[dict] = None

    try:
        async for chunk in llm.astream(final_messages, tools=[], tool_choice="none"):
            content = getattr(chunk, "content", "") or ""
            if not content:
                continue

            full_raw += content
            buf += content

            sents, buf, qtypes, raw = strip_and_split_streaming(buf, carry_partial=carry_partial)

            # Track partial classify region (if any)
            if "[[CLASSIFY]]" in buf and qtypes is None:
                # keep only the last appearance as the partial tail
                idx = buf.rfind("[[CLASSIFY]]")
                carry_partial = buf[idx:]
            else:
                carry_partial = None

            if qtypes:
                collected_types = qtypes
                raw_cls = raw

            for s in sents:
                s = s.strip()
                if s:
                    try:
                        await on_sentence(s)
                    except Exception:
                        log.exception("[generate] on_sentence failed; continuing")

        # Final flush on remaining buffer (still suppress classify)
        if buf.strip():
            sents, buf2, qtypes, raw = strip_and_split_streaming(buf, carry_partial=carry_partial)
            if qtypes:
                collected_types = qtypes
                raw_cls = raw
            for s in sents:
                s = s.strip()
                if s:
                    try:
                        await on_sentence(s)
                    except Exception:
                        log.exception("[generate] on_sentence(final) failed; continuing")
            buf = buf2
    except Exception:
        log.exception("[generate] streaming failed")
        if not full_raw:
            full_raw = "Sorry, I hit an error while generating the response."

    # Final pass: strip any trailing classify from the complete raw
    clean_text, final_types, raw_final = extract_question_types(full_raw)

    # Prefer types detected mid-stream (earlier) if available
    qtypes = collected_types or final_types
    if qtypes:
        state["question_type"] = qtypes
    if raw_cls or raw_final:
        state.setdefault("meta_extra", {})["raw_question_type"] = raw_cls or raw_final

    state["answer"] = (clean_text or full_raw).strip() or "I don’t have enough information to answer that."
    log.info("[stream] answer_len=%d qtypes=%s", len(state["answer"]), qtypes or [])
    return state


# ==========================================================
# 4️⃣ Persistence
# ==========================================================
async def n_persist(state: QAState) -> QAState:
    """Persist the chat record, citations, and meta details into DB."""
    cits: List[Dict[str, Any]] = []
    for h in (state.get("hits") or [])[:6]:
        cid = h.get("chunk_id") or h.get("id")
        scores = h.get("scores") or {}
        try:
            score = float(scores.get("rerank") or scores.get("hybrid") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        cits.append({"chunk_id": cid, "title": h.get("title"), "score": score})

    timings = dict(state.get("timings") or {})
    response_time_ms = int(timings.get("total_ms") or 0)

    meta = {
        "schema": "engine.v1",
        "tools_called": [s.get("name") for s in (state.get("tool_successes") or [])]
                         + [e.get("name") for e in (state.get("tool_errors") or [])],
        "tool_errors": state.get("tool_errors") or [],
        "retrieved": len(state.get("hits") or []),
        "response_time_ms": response_time_ms,
        "timings": timings
    }

    # --- Normalize & default question_type ---
    qtypes = state.get("question_type")

    # Coerce to list
    if isinstance(qtypes, str):
        qtypes = [qtypes]
    elif not isinstance(qtypes, (list, tuple)):
        qtypes = list(qtypes or [])  # handles None → []

    # Filter to allowed; default if empty
    qtypes = [t for t in qtypes if t in ALLOWED_QUESTION_TYPES] or ["General_Other"]

    # Always include question_type in meta (now guaranteed non-empty)
    meta["question_type"] = qtypes

    # Merge any extra metadata (e.g., raw classify JSON)
    if state.get("meta_extra"):
        meta.update(state["meta_extra"])

    @sync_to_async
    def _write():
        with transaction.atomic():
            Chat.objects.create(
                visitor_id=state.get("visitor_id", ""),
                query=state.get("query", ""),
                answer=state.get("answer", ""),
                citations=cits,
                meta=meta,
            )

    try:
        await _write()
        log.info(
            "[persist] wrote chat: retrieved=%d tools=%d resp_ms=%d",
            len(state.get("hits") or []), len(meta["tools_called"]), response_time_ms
        )
    except Exception:
        log.exception("[persist] failed to write Chat")

    return state
