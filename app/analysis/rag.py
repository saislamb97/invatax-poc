# analysis/rag.py
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional, Dict, Any

from langgraph.graph import StateGraph

from analysis.nodes import (
    QAState,
    n_setup,
    n_embed,
    n_collect_agents,      # async
    n_retrieve_history,    # sync (run in thread)
    n_retrieve_context,    # sync (run in thread)
    n_assemble_context,
    planner_node,
    executor_node,
    stream_answer,
    n_persist,
)

log = logging.getLogger(__name__)


class Rag:
    """
    Pipeline:
      setup -> embed -> collect_agents -> retrieve_history -> retrieve_context
      -> assemble_context -> planner -> executor -> generate -> persist
    """

    def __init__(
        self,
        *,
        queue: Optional[asyncio.Queue] = None,
        do_retrieval: bool = True,
        persist: bool = True,
    ):
        self.queue = queue
        self._do_retrieval = do_retrieval
        self._persist = persist
        self._graph = None

    # -------- Node wrappers --------
    async def _setup(self, s: QAState) -> QAState:
        out = n_setup(s)
        # initialize timing start
        out.setdefault("timings", {})
        out["timings"]["start"] = time.perf_counter()
        return out

    async def _embed(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = n_embed(s)
        out.setdefault("timings", {})
        out["timings"]["embed_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _collect_agents(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = await n_collect_agents(s)
        out.setdefault("timings", {})
        out["timings"]["collect_agents_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _retrieve_history(self, s: QAState) -> QAState:
        if not self._do_retrieval:
            s["hist_rows"] = []
            log.info("[analysis:Rag] retrieval disabled -> skipping history")
            return s
        t0 = time.perf_counter()
        out = await asyncio.to_thread(n_retrieve_history, s)
        out.setdefault("timings", {})
        out["timings"]["retrieve_history_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _retrieve_context(self, s: QAState) -> QAState:
        if not self._do_retrieval:
            s["ctx_knowledge"], s["ctx_chats"] = {}, {}
            log.info("[analysis:Rag] retrieval disabled -> skipping context")
            return s
        t0 = time.perf_counter()
        out = await asyncio.to_thread(n_retrieve_context, s)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        out.setdefault("timings", {})
        out["timings"]["retrieve_context_ms"] = elapsed_ms
        log.info("[analysis:Rag] context retrieval in %.1fms", elapsed_ms)
        return out

    async def _assemble_context(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = n_assemble_context(s)
        out.setdefault("timings", {})
        out["timings"]["assemble_context_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _planner(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = await planner_node(s)
        out.setdefault("timings", {})
        out["timings"]["planner_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _executor(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = await executor_node(s)
        out.setdefault("timings", {})
        out["timings"]["executor_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _generate(self, s: QAState) -> QAState:
        t0 = time.perf_counter()

        async def _on_sentence(text: str):
            if not text:
                return
            if self.queue:
                log.debug("[analysis:Rag] stream sentence (len=%d) preview=%r", len(text), text[:160])
                await self.queue.put({"type": "text_response", "text": text, "sender": "AI"})

        out = await stream_answer(s, on_sentence=_on_sentence)
        ans = out.get("answer", "") or ""
        log.info("[analysis:Rag] final answer (len=%d) preview=%r", len(ans), ans[:200])
        log.debug("[analysis:Rag] final answer FULL >>> %s", ans)

        out.setdefault("timings", {})
        out["timings"]["generate_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _persist_node(self, s: QAState) -> QAState:
        """
        Final node: write analysis result (if enabled) and finalize timings.
        """
        t0 = time.perf_counter()
        s.setdefault("timings", {})

        # --- finalize total BEFORE persist so n_persist sees it ---
        end_before = time.perf_counter()
        s["timings"]["end"] = end_before
        start = s["timings"].get("start", end_before)
        s["timings"]["total_ms"] = int((end_before - start) * 1000)

        if not self._persist:
            s["timings"]["persist_ms"] = 0
            return s

        # ---- Persist ----
        out = await n_persist(s)

        # add persist duration (does not affect total_ms)
        out.setdefault("timings", {})
        out["timings"]["persist_ms"] = int((time.perf_counter() - t0) * 1000)

        return out

    # -------- Graph wiring --------
    def _build_graph(self):
        g = StateGraph(QAState, configurable={"thread_id"})
        g.add_node("setup",            self._setup)
        g.add_node("embed",            self._embed)
        g.add_node("collect_agents",   self._collect_agents)
        g.add_node("retrieve_history", self._retrieve_history)
        g.add_node("retrieve_context", self._retrieve_context)
        g.add_node("assemble_context", self._assemble_context)
        g.add_node("planner",          self._planner)
        g.add_node("executor",         self._executor)
        g.add_node("generate",         self._generate)
        g.add_node("persist",          self._persist_node)

        g.set_entry_point("setup")
        g.add_edge("setup",            "embed")
        g.add_edge("embed",            "collect_agents")
        g.add_edge("collect_agents",   "retrieve_history")
        g.add_edge("retrieve_history", "retrieve_context")
        g.add_edge("retrieve_context", "assemble_context")
        g.add_edge("assemble_context", "planner")
        g.add_edge("planner",          "executor")
        g.add_edge("executor",         "generate")
        g.add_edge("generate",         "persist")
        g.set_finish_point("persist")

        return g.compile()

    # -------- Runner --------
    async def run(
        self,
        *,
        user_id: int,
        query: str,
        session_id: Optional[int] = None,
        bot_ids: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        state: QAState = {
            "user_id": user_id,
            "session_id": session_id,
            "bot_ids": list(bot_ids or []),
            "query": (query or "").strip(),
            "tool_names": [],
            "timings": {},  # <-- initialize container
        }

        if self._graph is None:
            self._graph = self._build_graph()

        final_state: QAState = {}

        try:
            async for out in self._graph.astream(state, {"configurable": {"thread_id": str(session_id or "")}}):
                final_state = next(iter(out.values()), final_state)
        except asyncio.CancelledError:
            if self.queue:
                await self.queue.put({"type": "cancel", "message": "Streaming was cancelled."})
            raise
        except Exception:
            log.exception("[analysis:Rag] execution error")
            if self.queue:
                await self.queue.put({"type": "error", "message": "Analysis RAG execution failed."})
        finally:
            if self.queue:
                try:
                    await self.queue.put({"type": "response_stop"})
                finally:
                    await self.queue.put(None)

        return {
            "answer": final_state.get("answer", "") or "No response generated.",
            "timings": final_state.get("timings", {}),  # includes per-stage + total_ms
        }
