# engine/rag.py
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional, Dict, Any

from langgraph.graph import StateGraph

from engine.nodes import (
    QAState,
    n_agent_profile, n_embed, n_retrieve, n_rerank, n_assemble,
    planner_node, executor_node, stream_answer, n_persist,
)

log = logging.getLogger(__name__)

class Rag:
    """
    Pipeline:
      agent_profile -> embed -> retrieve -> rerank -> assemble
      -> planner (auto tools) -> executor (run tools)
      -> generate (stream) -> persist
    """

    def __init__(self, *, queue: Optional[asyncio.Queue] = None, do_retrieval: bool = True, persist: bool = True):
        self.queue = queue
        self._do_retrieval = do_retrieval
        self._persist = persist
        self._graph = None

    # -------- Node wrappers (with timings) --------
    async def _agent_profile(self, s: QAState) -> QAState:
        # init timings + start
        s.setdefault("timings", {})
        s["timings"]["start"] = time.perf_counter()

        t0 = time.perf_counter()
        out = await n_agent_profile(s)
        (out.setdefault("timings", {}))["agent_profile_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _embed(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = n_embed(s)
        (out.setdefault("timings", {}))["embed_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _retrieve_pack(self, s: QAState) -> QAState:
        if not self._do_retrieval:
            s["candidates"], s["hits"], s["chat_hits"], s["context"] = [], [], [], ""
            return s

        timings = s.setdefault("timings", {})

        t0 = time.perf_counter()
        s = await n_retrieve(s)   # async retrieve (knowledge + chats)
        timings["retrieve_ms"] = int((time.perf_counter() - t0) * 1000)

        t1 = time.perf_counter()
        s = n_rerank(s)
        timings["rerank_ms"] = int((time.perf_counter() - t1) * 1000)

        t2 = time.perf_counter()
        s = n_assemble(s)
        timings["assemble_ms"] = int((time.perf_counter() - t2) * 1000)

        return s

    async def _planner(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = await planner_node(s)
        (out.setdefault("timings", {}))["planner_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _executor(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = await executor_node(s)
        (out.setdefault("timings", {}))["executor_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _generate(self, s: QAState) -> QAState:
        async def _on_sentence(text: str):
            if self.queue:
                await self.queue.put({"type": "text_response", "text": text, "sender": "AI"})
        t0 = time.perf_counter()
        out = await stream_answer(s, on_sentence=_on_sentence)
        (out.setdefault("timings", {}))["generate_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _persist_node(self, s: QAState) -> QAState:
        """
        Final node: write to DB (if enabled) and finalize timings.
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

        # ---- Do DB persist ----
        out = await n_persist(s)

        # record persist duration (leave total_ms untouched)
        out.setdefault("timings", {})
        out["timings"]["persist_ms"] = int((time.perf_counter() - t0) * 1000)

        return out

    # -------- Graph wiring --------
    def _build_graph(self):
        g = StateGraph(QAState, configurable={"bot_id"})
        g.add_node("agent_profile", self._agent_profile)
        g.add_node("embed",         self._embed)
        g.add_node("retrieve_pack", self._retrieve_pack)
        g.add_node("planner",       self._planner)
        g.add_node("executor",      self._executor)
        g.add_node("generate",      self._generate)
        g.add_node("persist",       self._persist_node)

        g.set_entry_point("agent_profile")
        g.add_edge("agent_profile", "embed")
        g.add_edge("embed",         "retrieve_pack")
        g.add_edge("retrieve_pack", "planner")
        g.add_edge("planner",       "executor")
        g.add_edge("executor",      "generate")
        g.add_edge("generate",      "persist")
        g.set_finish_point("persist")

        return g.compile()

    # -------- Runner --------
    async def run(
        self,
        *,
        user_id: int,
        agent_id: Optional[int],
        query: str,
        visitor_id: Optional[str] = None,
        bot_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        state: QAState = {
            "user_id": user_id,
            "agent_id": agent_id,
            "bot_id": bot_id or None,
            "visitor_id": visitor_id or "",
            "query": (query or "").strip(),
            "tool_names": [],
            "timings": {},  # container exists from the start
        }

        if self._graph is None:
            self._graph = self._build_graph()

        final_state: QAState = {}

        try:
            async for out in self._graph.astream(state, {"configurable": {"thread_id": visitor_id or ""}}):
                final_state = next(iter(out.values()), final_state)
        except asyncio.CancelledError:
            if self.queue:
                await self.queue.put({"type": "cancel", "message": "Streaming was cancelled."})
            raise
        except Exception:
            log.exception("[Rag] execution error")
            if self.queue:
                await self.queue.put({"type": "error", "message": "RAG execution failed."})
        finally:
            if self.queue:
                await self.queue.put({"type": "response_stop"})
                await self.queue.put(None)

        return {
            "answer": final_state.get("answer", "") or "No response generated.",
            "visitor_id": final_state.get("visitor_id", visitor_id or ""),
            "timings": final_state.get("timings", {}),  # contains per-stage + total_ms
        }
