from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Optional, Dict, Any

from langgraph.graph import StateGraph

from engine.nodes import (
    QAState,
    n_prepare_agent, n_retrieve_context,
    planner_node, executor_node, stream_answer, n_persist, n_report_stats,
)

log = logging.getLogger(__name__)


class Rag:
    """
    RAG Pipeline:
      prepare_agent -> retrieve_context
      -> planner (tool reasoning) -> executor (tool runs)
      -> generate (stream answer) -> persist (DB save) -> report_stats (YourTax)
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

    # ==========================================================
    # Node Wrappers (with timings)
    # ==========================================================

    async def _prepare_agent(self, s: QAState) -> QAState:
        s.setdefault("timings", {})
        s["timings"]["start"] = time.perf_counter()
        t0 = time.perf_counter()
        out = await n_prepare_agent(s)
        out["timings"]["prepare_agent_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _retrieve_context(self, s: QAState) -> QAState:
        if not self._do_retrieval:
            s["candidates"], s["hits"], s["chat_hits"], s["context"] = [], [], [], ""
            return s

        t0 = time.perf_counter()
        out = await n_retrieve_context(s)
        out["timings"]["retrieve_context_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _planner(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = await planner_node(s)
        out["timings"]["planner_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _executor(self, s: QAState) -> QAState:
        t0 = time.perf_counter()
        out = await executor_node(s)
        out["timings"]["executor_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _generate(self, s: QAState) -> QAState:
        """
        Stream answer to client as sentences are generated.
        """
        async def _on_sentence(text: str):
            if self.queue:
                await self.queue.put({"type": "text_response", "text": text, "sender": "AI"})

        t0 = time.perf_counter()
        out = await stream_answer(s, on_sentence=_on_sentence)
        out["timings"]["generate_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _persist_node(self, s: QAState) -> QAState:
        """
        Persist chat + citations to DB, update total timings.
        """
        t0 = time.perf_counter()
        s.setdefault("timings", {})

        # Finalize total time (for stats 'time_used')
        end_before = time.perf_counter()
        s["timings"]["end"] = end_before
        start = s["timings"].get("start", end_before)
        s["timings"]["total_ms"] = int((end_before - start) * 1000)

        if not self._persist:
            s["timings"]["persist_ms"] = 0
            return s

        out = await n_persist(s)
        out["timings"]["persist_ms"] = int((time.perf_counter() - t0) * 1000)
        return out

    async def _report_stats(self, s: QAState) -> QAState:
        """
        Final node: report chat stats to YourTax and notify client.
        """
        t0 = time.perf_counter()
        out = await n_report_stats(s)
        out["timings"]["report_stats_ms"] = int((time.perf_counter() - t0) * 1000)

        if self.queue:
            rep = out.get("__stats_report__") or {}
            msg = {
                "type": "stats_report",
                "ok": bool(rep.get("ok")),
                "status_code": rep.get("status_code"),
                "message": (rep.get("response_json") or {}).get("message")
                           or rep.get("error")
                           or (rep.get("response_text") or "")[:240],
                "sent": rep.get("sent") or {},
                "service": "YourTax",
            }
            try:
                await self.queue.put(msg)
            except Exception:
                log.exception("[Rag] failed to emit stats_report")
        return out

    # ==========================================================
    # Graph Wiring
    # ==========================================================
    def _build_graph(self):
        """
        prepare_agent -> retrieve_context -> planner -> executor -> generate -> persist -> report_stats
        """
        g = StateGraph(QAState, configurable={"thread_id"})

        g.add_node("prepare_agent", self._prepare_agent)
        g.add_node("retrieve_context", self._retrieve_context)
        g.add_node("planner", self._planner)
        g.add_node("executor", self._executor)
        g.add_node("generate", self._generate)
        g.add_node("persist", self._persist_node)
        g.add_node("report_stats", self._report_stats)

        g.set_entry_point("prepare_agent")
        g.add_edge("prepare_agent", "retrieve_context")
        g.add_edge("retrieve_context", "planner")
        g.add_edge("planner", "executor")
        g.add_edge("executor", "generate")
        g.add_edge("generate", "persist")
        g.add_edge("persist", "report_stats")
        g.set_finish_point("report_stats")

        return g.compile()

    # ==========================================================
    # Runner
    # ==========================================================
    async def run(
        self,
        *,
        query: str,
        agent_id: int,
        visitor_id: str,
    ) -> Dict[str, Any]:
        """
        Run the full RAG pipeline.
        Returns answer + timing details (+ stats_report if available).
        """
        state: QAState = {
            "query": (query or "").strip(),
            "agent_id": agent_id,
            "visitor_id": visitor_id,
            "tool_names": [],
            "timings": {},
        }

        if self._graph is None:
            self._graph = self._build_graph()

        final_state: QAState = {}

        # Unique id for the graph run (internal)
        thread_id = f"{visitor_id}-{uuid.uuid4().hex[:8]}"

        try:
            async for out in self._graph.astream(state, {"configurable": {"thread_id": thread_id}}):
                final_state = next(iter(out.values()), final_state)
        except asyncio.CancelledError:
            if self.queue:
                await self.queue.put({"type": "cancel", "message": "Streaming cancelled."})
            raise
        except Exception:
            log.exception("[Rag] Execution error")
            if self.queue:
                await self.queue.put({"type": "error", "message": "RAG execution failed."})
        finally:
            if self.queue:
                await self.queue.put({"type": "response_stop"})
                await self.queue.put(None)

        return {
            "answer": final_state.get("answer", "") or "No response generated.",
            "timings": final_state.get("timings", {}),
            "stats_report": final_state.get("__stats_report__", {}),
        }
