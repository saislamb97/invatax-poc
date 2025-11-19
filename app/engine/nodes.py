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
from engine.tools.registry import AGENT_TOOLS, TOOLS_SCHEMA, set_tool_context
from engine.classify import (
    ALLOWED_QUESTION_TYPES,
    extract_question_types,
    strip_and_split_streaming,
)
from memory.models import Chat, Visitor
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
    max_tool_injections: int = 3           # short list in feedback; raw blocks are fully injected
    assembly_reserved_tokens: int = 3000   # keep room for the model's answer
    poll_timeout_s: int = 120              # terminal wait overall cap per tool (long-running)
    poll_interval_s: float = 1.0           # polling interval when status == pending
    protect_prefixes: Tuple[str, ...] = ("[tool:raw", "[tool:errors]", "[require:classify]")
    terminal_states: Tuple[str, ...] = ("succeeded", "failed", "error", "done")

S = Settings()

# YourTax Chat Stats configuration (env-driven)
YOURTAX_BASE = os.getenv("YOURTAX_STATS_BASE_URL", "https://api.yourtax.my/api/")
YOURTAX_TOKEN = os.getenv("YOURTAX_STATS_TOKEN") or os.getenv("YOURTAX_API_TOKEN")
YOURTAX_ORIGIN = os.getenv("YOURTAX_ALLOWED_ORIGIN", "https://invatex.tm8.ai/")

# ==========================================================
# LLM setup
# ==========================================================
_cfg = get_llm_config()
OPENAI_MODEL = _cfg.text_model if _cfg else os.getenv("OPENAI_MODEL", "gpt-4o-mini")
llm = ChatOpenAI(model=OPENAI_MODEL)

QuestionType = Literal["Tax_Filing", "Tax_Refund", "Tax_Compliance", "General_Other"]

# ==========================================================
# Shared State definition
# ==========================================================
class QAState(TypedDict, total=False):
    # inputs
    agent_id: int | None
    chat_id: int | None
    visitor_id: int | str  # NOTE: should be the Visitor PK (int); str OK if numeric
    query: str

    # derived
    system_agent: str
    context: str
    candidates: List[Dict[str, Any]]
    hits: List[Dict[str, Any]]
    chat_hits: List[Dict[str, Any]]

    # planner
    __planner_msgs__: List[BaseMessage]
    __planner_calls__: List[Dict[str, Any]]

    # tools
    tool_outputs: List[str]     # [tool:raw ...] blocks (full, untruncated)
    tool_feedbacks: str         # human-friendly short summary
    tool_successes: List[Dict[str, str]]
    tool_errors: List[Dict[str, str]]

    # final
    answer: str
    timings: Dict[str, float]

    # classification
    question_type: NotRequired[List[QuestionType]]
    meta_extra: NotRequired[Dict[str, Any]]

    # additional (YourTax stats)
    files_count: NotRequired[int]           # parsed from classify tail (optional)
    __thread_id__: NotRequired[str]         # Visitor.thread_id for YourTax API call
    __stats_report__: NotRequired[Dict[str, Any]]  # result of posting stats

    # cached agent fields for tools context
    __agent_bot_id__: Optional[str]
    __agent_user_id__: Optional[int]


# ==========================================================
# Helpers
# ==========================================================
def _fallback_system_prompt(state: QAState) -> str:
    sys_agent = (state.get("system_agent") or "").strip()
    guidance = (
        "You are a precise, helpful assistant.\n"
        "- If tools are useful, call them.\n"
        "- Only confirm external actions when tools succeed.\n"
        "- Prefer concise factual answers with exact names and dates.\n"
        "When you see blocks like [tool:raw name=...]<<<...>>> treat them as authoritative facts."
    )
    context = f"# Retrieved knowledge\n{state.get('context') or '(none)'}"
    return "\n\n".join([p for p in (sys_agent, guidance, context) if p])

@sync_to_async
def _get_agent(agent_id: int):
    return get_agent(agent_id=agent_id)

@sync_to_async
def _get_thread_id_for_visitor(visitor_id: int | str) -> str:
    try:
        pk = int(visitor_id) if isinstance(visitor_id, str) else visitor_id
    except Exception:
        pk = visitor_id
    try:
        v = Visitor.objects.only("thread_id").get(pk=pk)
        return v.thread_id or ""
    except Visitor.DoesNotExist:
        return ""

def _toksum(msgs: List[BaseMessage]) -> int:
    return sum(count_tokens(m) for m in msgs)

def _elapsed_ms(t0: float) -> float:
    return (time.monotonic() - t0) * 1000.0

def safe_json(obj: Any) -> str:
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
    limits = get_token_limits()
    allowed_total = max(1024, limits.token_limit - reserved_tokens)

    messages: List[BaseMessage] = list(base_messages)

    # brief tool summary
    if tool_summaries:
        messages.append(SystemMessage(content=str(tool_summaries)))

    # inject raw tool blocks; protect with prefix
    for block in tool_blocks or []:
        if not any(str(block).startswith(p) for p in S.protect_prefixes):
            block = f"[tool:raw]<<<\n{block}\n>>>"
        messages.append(SystemMessage(content=block))

    total_before = _toksum(messages)
    if total_before <= allowed_total:
        return messages

    # protect: (1) any protected prefix, (2) last HumanMessage (the current user query)
    protected_idx = {
        i for i, m in enumerate(messages)
        if isinstance(getattr(m, "content", ""), str)
        and any(str(m.content).startswith(p) for p in S.protect_prefixes)
    }
    last_human_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage):
            last_human_idx = i
            break
    if last_human_idx >= 0:
        protected_idx.add(last_human_idx)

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
            len(dropped), ", ".join(f"{k}@{i}:{t}" for i, k, t in dropped),
        )
    return messages

# ==========================================================
# Tool polling helper (supports pending jobs)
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
    t0 = time.monotonic()

    def expired() -> bool:
        return (time.monotonic() - t0) >= timeout_s

    result = await run_tool(impl, initial_args)
    if not isinstance(result, dict) or "status" not in result:
        return result

    status = str(result.get("status") or "").lower()
    job_id = result.get("job_id")

    if status in S.terminal_states:
        return result

    if status != "pending" or not job_id:
        return result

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
        if status in S.terminal_states:
            return result

# ==========================================================
# 1) Agent + Retrieval
# ==========================================================
async def n_prepare_agent(state: QAState) -> QAState:
    """Prepare agent preamble and normalize query text."""
    agent_id = state.get("agent_id")
    a = await _get_agent(agent_id) if agent_id else None

    if not a:
        state["system_agent"] = ""
        log.warning("[agent] not found id=%s", agent_id)
        return state

    preamble = make_agent_preamble(a)
    raw_query = state.get("query") or ""
    state["query"] = truncate_string_to_token_limit(raw_query).strip()
    state["system_agent"] = preamble

    # cache minimal agent info for tool context later
    state["__agent_bot_id__"] = str(getattr(a, "bot_id", "") or "")
    state["__agent_user_id__"] = getattr(a, "user_id", None)

    # cache thread id for later stats call
    thread_id = await _get_thread_id_for_visitor(state.get("visitor_id"))
    if thread_id:
        state["__thread_id__"] = thread_id

    return state

async def n_retrieve_context(state: QAState) -> QAState:
    """Retrieve knowledge & chat history and build textual context."""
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
    return state

# ==========================================================
# 2) Planner
# ==========================================================
def _build_router_system_prompt() -> str:
    """
    Router rules for your current toolset:
    - LIST/SHOW documents → documents_list(query=<term or empty>)
    - FETCH document(s) by title/filename/keywords → documents_fetch(query=..., limit<=5)
    - QUESTION about content → documents_analyze(question=..., search_query=<term or empty>)
    - General lookups → search_wikipedia(query=...)
    Use a single best tool call per user request. Do NOT claim you'll do it later: call the tool now.
    """
    return (
        "Router rules:\n"
        "- LIST/SHOW documents -> documents_list(query=<term or empty>).\n"
        "- FETCH documents -> documents_fetch(query=...).\n"
        "- QUESTION about content -> documents_analyze(question=..., search_query=<optional term>).\n"
        "- General lookup -> search_wikipedia(query=...).\n"
        "- If user references 'those files' with no names, set search_query=\"\".\n"
    ).strip()

async def planner_node(state: QAState) -> QAState:
    """Build planner prompt and let the model decide which tools to invoke."""
    query = (state.get("query") or "").strip()

    sys = (
        (state.get("system_agent") or "").strip()
        + "\n\nYou are a precise, helpful assistant.\n"
          "- If tools are useful, call them.\n"
          "- Only confirm external actions when tools succeed.\n"
          "- Prefer concise factual answers with exact names and dates.\n"
          "When you see blocks like [tool:raw name=...]<<<...>>> treat them as authoritative facts.\n"
          "- When listing documents, include titles and file_names in your summary.\n"
          "- Do not invent file names; only use what tools return.\n"
          "- If documents were analyzed, summarize key insights succinctly.\n"
        f"# Retrieved knowledge\n{state.get('context') or '(none)'}\n\n"
        f"# Router rules\n{_build_router_system_prompt()}"
    )

    history_msgs = build_history_from_chats(state.get("chat_hits", []), truncate_fn=truncate_string_to_token_limit)
    msgs: List[BaseMessage] = [SystemMessage(content=sys), *history_msgs, HumanMessage(content=query)]
    msgs = trim_messages_to_token_limit(msgs)

    try:
        ai_msg = await llm.ainvoke(msgs, tools=TOOLS_SCHEMA, tool_choice="auto")
    except Exception as e:
        log.exception("[planner] failed")
        state["__planner_msgs__"] = msgs
        state["__planner_calls__"] = []
        state.setdefault("errors", []).append({"planner": str(e)})
        return state

    tool_calls = (getattr(ai_msg, "tool_calls", []) or [])[: S.max_tool_calls]
    state["__planner_msgs__"] = msgs
    state["__planner_calls__"] = tool_calls
    return state

# ==========================================================
# 3) Executor (tools)
# ==========================================================
async def executor_node(state: QAState) -> QAState:
    """Execute planner tool calls, block for completion, capture raw outputs + user summaries."""
    tool_calls = state.get("__planner_calls__") or []

    # Ensure tool context for visitor-scoped tools
    bot_id = state.get("__agent_bot_id__") or ""
    user_id = state.get("__agent_user_id__")
    visitor_id = state.get("visitor_id")
    try:
        # allow string numeric visitor_id
        visitor_pk = int(visitor_id) if isinstance(visitor_id, str) else visitor_id
    except Exception:
        visitor_pk = visitor_id

    set_tool_context({
        "visitor_id": visitor_pk,
        "bot_id": bot_id,
        "agent_id": state.get("agent_id"),
        "user_id": user_id,
    })

    successes: List[Dict[str, str]] = []
    errors: List[Dict[str, str]] = []

    async def _execute_blocking(call: Dict[str, Any]) -> Tuple[str, Optional[str], Optional[str]]:
        name = (call.get("name") or "").strip()
        args = call.get("args") or {}
        impl = AGENT_TOOLS.get(name)
        if not impl:
            return name, None, "tool not enabled"

        try:
            out = await asyncio.wait_for(
                wait_for_tool_completion(impl, args, timeout_s=max(S.tool_timeout_s, S.poll_timeout_s)),
                timeout=max(S.tool_timeout_s, S.poll_timeout_s + 10),
            )
        except asyncio.CancelledError:
            return name, None, "cancelled"
        except asyncio.TimeoutError:
            return name, None, f"timeout after {max(S.tool_timeout_s, S.poll_timeout_s)}s"
        except Exception as e:
            return name, None, f"exception: {e!s}"

        return name, safe_json(out), None

    if tool_calls:
        results = await asyncio.gather(*(_execute_blocking(c) for c in tool_calls), return_exceptions=False)
        for name, ok, err in results:
            if err:
                errors.append({"name": name, "reason": err})
            else:
                successes.append({"name": name, "output": ok})

    # Build feedback + raw injections
    parts: List[str] = []
    injections: List[str] = []

    if successes:
        parts.append("Tool results:")
        parts.extend(f"- {s['name']}: ok" for s in successes[: S.max_tool_injections])
        injections.extend(f"[tool:raw name={s['name']}]<<<\n{s['output']}\n>>>" for s in successes)

    if errors:
        if not parts:
            parts.append("Tool attempts:")
        parts.append("Failures encountered:")
        parts.extend(f"- {e['name']}: {e['reason']}" for e in errors)
        injections.append(
            "[tool:errors]<<<\n" + "\n".join(f"- {e['name']}: {e['reason']}" for e in errors) + "\n>>>"
        )
        parts.append("Explain the failure clearly; don't claim success.")

    state["tool_outputs"] = injections
    state["tool_feedbacks"] = "\n".join(parts) if parts else ""
    state["tool_successes"] = successes
    state["tool_errors"] = errors
    return state

# ==========================================================
# 4) Streaming Answer
# ==========================================================
async def stream_answer(state: QAState, on_sentence) -> QAState:
    """
    Stream generation; inject tool results and require a trailing [[CLASSIFY]] line.
    The classifier line is suppressed from user output but captured into state.meta.
    Also capture optional 'count_file' to support YourTax stats.
    """
    base_messages = list(state.get("__planner_msgs__") or [])
    if not base_messages:
        base_messages = [SystemMessage(content=_fallback_system_prompt(state))]

    # add a protected classification requirement as final instruction
    classify_instruction = (
        "[require:classify]<<<\n"
        "### Classification\n"
        "At the very end of your message, append exactly one line in this format:\n"
        '[[CLASSIFY]] {"question_type": ["Tax_Filing" | "Tax_Refund" | "Tax_Compliance" | "General_Other"], '
        '"count_file": <nonnegative integer>}\n'
        "- Include one or more labels in 'question_type'. If unsure, include \"General_Other\".\n"
        "- 'count_file' MUST be derived ONLY from the tool summaries.\n"
        "  Count the number of documents explicitly reported by tool outputs, e.g.:\n"
        "    • “Found X document(s)”\n"
        "    • “Fetched X document(s)”\n"
        "    • “Analyzed X document(s)”\n"
        "  These appear in [tool:raw ...] blocks or the ‘Tool results’ summary.\n"
        "  Do NOT infer from user text. Do NOT guess. If no document counts were mentioned by tools, return 0.\n"
        "Do not add any other text after this JSON line.\n"
        ">>>"
    )

    base_messages.append(SystemMessage(content=classify_instruction))

    final_messages = _assemble_messages_with_protection(
        base_messages=base_messages,
        tool_summaries=(state.get("tool_feedbacks") or "").strip(),
        tool_blocks=list(state.get("tool_outputs") or []),
        reserved_tokens=S.assembly_reserved_tokens,
    )

    full_raw, buf = "", ""
    carry_partial: Optional[str] = None
    collected_types: Optional[List[str]] = None
    raw_cls: Optional[dict] = None
    files_count: Optional[int] = None

    def _try_extract_filecount(obj) -> Optional[int]:
        if isinstance(obj, dict):
            v = obj.get("count_file")
            if v is None:
                v = obj.get("files_uploaded_count") or obj.get("file_count")
            try:
                if v is None:
                    return None
                iv = int(v)
                return max(0, iv)
            except Exception:
                return None
        return None

    try:
        async for chunk in llm.astream(final_messages, tools=[], tool_choice="none"):
            content = getattr(chunk, "content", "") or ""
            if not content:
                continue

            full_raw += content
            buf += content

            sents, buf, qtypes, raw = strip_and_split_streaming(buf, carry_partial=carry_partial)

            if "[[CLASSIFY]]" in buf and qtypes is None:
                idx = buf.rfind("[[CLASSIFY]]")
                carry_partial = buf[idx:]
            else:
                carry_partial = None

            if qtypes:
                collected_types = qtypes
                raw_cls = raw
                fc = _try_extract_filecount(raw)
                if fc is not None:
                    files_count = fc

            for s in sents:
                s = s.strip()
                if s:
                    try:
                        await on_sentence(s)
                    except Exception:
                        log.exception("[generate] on_sentence failed; continuing")

        if buf.strip():
            sents, buf2, qtypes, raw = strip_and_split_streaming(buf, carry_partial=carry_partial)
            if qtypes:
                collected_types = qtypes
                raw_cls = raw
                fc = _try_extract_filecount(raw)
                if fc is not None:
                    files_count = fc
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

    clean_text, final_types, raw_final = extract_question_types(full_raw)
    if files_count is None:
        files_count = _try_extract_filecount(raw_final)

    qtypes = collected_types or final_types
    if qtypes:
        state["question_type"] = qtypes
    if raw_cls or raw_final:
        state.setdefault("meta_extra", {})["raw_question_type"] = raw_cls or raw_final

    if files_count is not None:
        state["files_count"] = files_count

    state["answer"] = (clean_text or full_raw).strip() or "I don’t have enough information to answer that."
    return state

# ==========================================================
# 5) Persistence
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

    # normalize question_type
    qtypes = state.get("question_type")
    if isinstance(qtypes, str):
        qtypes = [qtypes]
    elif not isinstance(qtypes, (list, tuple)):
        qtypes = list(qtypes or [])
    qtypes = [t for t in qtypes if t in ALLOWED_QUESTION_TYPES] or ["General_Other"]

    meta = {
        "schema": "engine.v1",
        "tools_called": [s.get("name") for s in (state.get("tool_successes") or [])]
                         + [e.get("name") for e in (state.get("tool_errors") or [])],
        "tool_errors": state.get("tool_errors") or [],
        "retrieved": len(state.get("hits") or []),
        "response_time_ms": response_time_ms,
        "timings": timings,
        "question_type": qtypes,
    }
    if state.get("meta_extra"):
        meta.update(state["meta_extra"])
    if "files_count" in state:
        meta["files_count"] = int(state["files_count"] or 0)

    # visitor_id should be the FK (int). If you passed a numeric string, it still works.
    visitor_id = state.get("visitor_id")

    @sync_to_async
    def _write():
        with transaction.atomic():
            chat = Chat.objects.create(
                visitor_id=visitor_id,
                query=state.get("query", ""),
                answer=state.get("answer", ""),
                citations=cits,
                meta=meta,
            )
            return chat.id

    try:
        chat_id = await _write()
        state["chat_id"] = chat_id
    except Exception:
        log.exception("[persist] failed to write Chat")

    return state

# ==========================================================
# 6) YourTax Stats reporter
# ==========================================================
async def n_report_stats(state: QAState) -> QAState:
    """
    Post chat stats to YourTax Chat Stats API (thread-specific).
    Sends: time_used (ms), question_type (single string), count_file (int).
    Stores status in state['__stats_report__'].
    """
    # Required pieces
    total_ms = int((state.get("timings") or {}).get("total_ms") or 0)
    qtypes = state.get("question_type") or ["General_Other"]
    question_type = (qtypes[0] if isinstance(qtypes, list) and qtypes else qtypes) or "General_Other"
    count_file = int(state.get("files_count") or 0)
    thread_id = state.get("__thread_id__") or ""

    # Basic validation
    if not thread_id:
        msg = "missing thread_id for visitor; skipping YourTax stats post"
        log.warning("[stats] %s", msg)
        state["__stats_report__"] = {"ok": False, "status_code": None, "error": msg}
        return state
    if not YOURTAX_TOKEN:
        msg = "YOURTAX_STATS_TOKEN not configured; skipping YourTax stats post"
        log.warning("[stats] %s", msg)
        state["__stats_report__"] = {"ok": False, "status_code": None, "error": msg}
        return state

    # Build request
    url = f"{YOURTAX_BASE.rstrip('/')}/chat/{thread_id}/stats/"
    headers = {
        "Authorization": f"Token {YOURTAX_TOKEN}",
        "Content-Type": "application/json",
        "Origin": YOURTAX_ORIGIN,
    }
    chat_id = state.get("chat_id")

    payload = {
        "time_used": total_ms,
        "question_type": question_type,
        "count_file": count_file,
        "chat_id": chat_id,   # ← add this
    }

    # NEW: log full payload before sending
    log.info("[stats] preparing payload for YourTax: thread=%s payload=%s", thread_id, safe_json(payload))

    # HTTP: prefer httpx if available, fall back to requests in a thread
    async def _post() -> Tuple[int, str, Optional[dict]]:
        try:
            import httpx  # type: ignore
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.post(url, json=payload, headers=headers)
                text = r.text
                try:
                    data = r.json()
                except Exception:
                    data = None
                return r.status_code, text, data
        except Exception as e_httpx:
            log.debug("[stats] httpx not available or failed: %s; falling back to requests", e_httpx)
            def _sync_post():
                import requests  # type: ignore
                r = requests.post(url, json=payload, headers=headers, timeout=10)
                text = r.text
                try:
                    data = r.json()
                except Exception:
                    data = None
                return r.status_code, text, data
            return await asyncio.to_thread(_sync_post)

    try:
        status, text, data = await _post()
        ok = 200 <= status < 300
        state["__stats_report__"] = {
            "ok": ok,
            "status_code": status,
            "response_json": data if isinstance(data, dict) else None,
            "response_text": (text or "")[:2000],
            "sent": {"time_used": total_ms, "question_type": question_type, "count_file": count_file, "chat_id": chat_id},
        }
        if ok:
            log.info("[stats] posted to YourTax: status=%s thread=%s", status, thread_id)
        else:
            log.warning("[stats] YourTax post failed: status=%s thread=%s body=%r", status, thread_id, text[:500])
    except Exception as e:
        err = f"exception during post: {e!s}"
        log.exception("[stats] %s", err)
        state["__stats_report__"] = {"ok": False, "status_code": None, "error": err}

    return state
