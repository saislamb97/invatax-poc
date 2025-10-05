# api/consumers/analysis.py
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.exceptions import DenyConnection

from analysis.models import Session
from analysis.rag import Rag

log = logging.getLogger(__name__)

# -------- Tunables / guardrails --------
CHUNK_PREVIEW_LEN   = 200          # log preview for chunks
ANSWER_PREVIEW_LEN  = 200
MAX_QUESTION_CHARS  = 4000         # trim + reject empty after trim
MAX_BOT_IDS         = 16
RUN_TIMEOUT_S       = 120          # hard cap per analysis run
QUEUE_DRAIN_TIMEOUT = 1.0          # drain leftover queue on cancel


def _fmt_local(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


@database_sync_to_async
def _load_session_with_agents(session_id: int, user_id: int) -> Optional[Session]:
    return (
        Session.objects
        .filter(id=session_id, user_id=user_id)
        .prefetch_related("agents")
        .first()
    )


class AnalysisConsumer(AsyncJsonWebsocketConsumer):
    # connection-scoped state
    user_id: int
    session_id: int
    allowed_bot_ids: set[str]
    agent_bot_ids: List[str]       # default selection for this connection
    current_task: Optional[asyncio.Task]

    # --------------- Lifecycle ---------------
    async def connect(self):
        user = self.scope.get("user")
        if not getattr(user, "is_authenticated", False):
            await self.close(code=4401)
            raise DenyConnection("Unauthorized")
        self.user_id = user.id
        self.current_task = None

        # Parse query params: ?session_id=123&agent_bot_ids=a,b,c
        qs = parse_qs((self.scope.get("query_string") or b"").decode("utf-8"))
        raw_session = (qs.get("session_id") or [None])[0]
        try:
            self.session_id = int(raw_session) if raw_session is not None else None  # type: ignore
        except Exception:
            self.session_id = None  # type: ignore

        if not self.session_id:
            await self.close(code=4400)
            raise DenyConnection("Missing or invalid session_id")

        raw_ids = (qs.get("agent_bot_ids") or [""])[0]
        requested_ids = [s.strip() for s in raw_ids.split(",") if s.strip()]
        if len(requested_ids) > MAX_BOT_IDS:
            requested_ids = requested_ids[:MAX_BOT_IDS]

        # Validate session ownership + build allowed bot set
        sess = await _load_session_with_agents(self.session_id, self.user_id)
        if not sess:
            await self.close(code=4403)
            raise DenyConnection("Invalid session_id or not owned by user")

        allowed = {str(a.bot_id) for a in sess.agents.all() if getattr(a, "bot_id", None)}
        self.allowed_bot_ids = allowed

        if requested_ids:
            bad = [bid for bid in requested_ids if bid not in allowed]
            if bad:
                await self.close(code=4403)
                raise DenyConnection(f"agent_bot_ids not in session: {bad}")
            self.agent_bot_ids = requested_ids
        else:
            self.agent_bot_ids = sorted(allowed)

        await self.accept()
        await self.send_json({
            "type": "analysis_connected",
            "user_id": self.user_id,
            "session_id": self.session_id,
            "agent_bot_ids": self.agent_bot_ids,
        })
        log.info(
            "[analysis/ws] connected user=%s session=%s bots=%s",
            self.user_id, self.session_id, self.agent_bot_ids
        )

    async def disconnect(self, close_code):
        # await self._cancel_running("disconnect")
        # log.info(
        #     "[analysis/ws] user_id=%s disconnected (code=%s). "
        #     "Any active analysis task has been cancelled to free resources.",
        #     self.user_id,
        #     close_code,
        # )
        log.info(
            "[analysis/ws] user_id=%s disconnected (code=%s). "
            "Analysis task will continue running in the background. "
            "Results can be retrieved later via API.",
            self.user_id,
            close_code,
        )

    # --------------- Incoming messages ---------------
    async def receive_json(self, content: Dict[str, Any], **kwargs):
        try:
            mtype = content.get("type")
            if mtype == "ping":
                await self.send_json({"type": "pong"})
                return
            if mtype != "analysis_query":
                await self.send_json({"type": "error", "message": f"Unknown type: {mtype}"})
                return

            # Validate / normalize payload
            question = (content.get("question") or "")[:MAX_QUESTION_CHARS].strip()
            if not question:
                await self.send_json({"type": "error", "message": "Question is empty."})
                return

            # Optional per-message agent override (subset of allowed)
            raw_ids = content.get("agent_bot_ids") or []
            override_ids = [str(x).strip() for x in raw_ids if str(x).strip()]
            if len(override_ids) > MAX_BOT_IDS:
                override_ids = override_ids[:MAX_BOT_IDS]

            if override_ids:
                bad = [bid for bid in override_ids if bid not in self.allowed_bot_ids]
                if bad:
                    await self.send_json({
                        "type": "error",
                        "message": "One or more agent_bot_ids are not part of this session.",
                        "invalid_ids": bad,
                        "allowed_ids": sorted(self.allowed_bot_ids),
                    })
                    return
                use_bot_ids = override_ids
            else:
                use_bot_ids = list(self.agent_bot_ids)

            browser_time = content.get("local_time") or _fmt_local(datetime.now())
            req_id = uuid.uuid4().hex[:8]

            log.info(
                "[analysis/ws][%s] query user=%s session=%s bots=%s len=%d preview=%r",
                req_id, self.user_id, self.session_id, use_bot_ids, len(question), question[:CHUNK_PREVIEW_LEN]
            )

            # Echo the question to the UI
            await self.send_json({"type": "analysis_text_query", "text": question, "local_time": browser_time})

            # Only one in-flight analysis
            await self._cancel_running("pre_new_request")

            # Launch run
            self.current_task = asyncio.create_task(
                self._run_analysis(req_id, question, use_bot_ids, browser_time)
            )
        except asyncio.CancelledError:
            log.warning("[analysis/ws] receive cancelled")
            raise
        except Exception as e:
            log.exception("[analysis/ws] receive error")
            await self.send_json({"type": "error", "message": str(e)})

    # --------------- Core runner ---------------
    async def _run_analysis(self, req_id: str, question: str, bot_ids: List[str], browser_time: str):
        try:
            await self.send_json({"type": "analysis_start"})
            stream_q: asyncio.Queue = asyncio.Queue()
            rag = Rag(queue=stream_q, do_retrieval=True, persist=True)

            # Pump stream concurrently
            pump_task = asyncio.create_task(self._pump_stream(stream_q, browser_time, req_id))

            # Hard timeout for the whole run
            try:
                result = await asyncio.wait_for(
                    rag.run(
                        user_id=self.user_id,
                        query=question,
                        session_id=self.session_id,
                        bot_ids=bot_ids,
                    ),
                    timeout=RUN_TIMEOUT_S,
                )
            except asyncio.TimeoutError:
                log.warning("[analysis/ws][%s] run timed out after %ss", req_id, RUN_TIMEOUT_S)
                await self.send_json({"type": "error", "message": "Analysis timed out"})
                # stop streaming & drain
                pump_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pump_task
                return

            # Ensure pump drains fully
            with contextlib.suppress(asyncio.CancelledError):
                await pump_task

            answer = (result or {}).get("answer", "") or ""
            timings = (result or {}).get("timings", {}) or {}

            log.info(
                "[analysis/ws][%s] done len=%d preview=%r",
                req_id, len(answer), answer[:ANSWER_PREVIEW_LEN]
            )
            await self.send_json({
                "type": "analysis_done",
                # "answer":  answer,  # full answer can be very long
                "timings": timings,
                "session_id": self.session_id,
                "agent_bot_ids": bot_ids,
            })
        except asyncio.CancelledError:
            log.info("[analysis/ws][%s] run cancelled", req_id)
            await self.send_json({"type": "analysis_cancelled"})
            raise
        except Exception as e:
            log.exception("[analysis/ws][%s] run failed", req_id)
            await self.send_json({"type": "error", "message": str(e)})
        finally:
            # Marker that mirrors chat consumer’s protocol
            with contextlib.suppress(Exception):
                await self.send_json({"type": "analysis_ended"})
            self.current_task = None
            log.debug("[analysis/ws][%s] run finished", req_id)

    # --------------- Streaming pump ---------------
    async def _pump_stream(self, q: asyncio.Queue, browser_time: str, req_id: str):
        try:
            idx = 0
            sj = self.send_json
            while True:
                item = await q.get()
                if item is None:
                    log.debug("[analysis/ws][%s] stream closed by producer", req_id)
                    break
                if not isinstance(item, dict):
                    continue

                t = item.get("type")
                if t == "text_response":
                    s = (item.get("text") or "").strip()
                    if not s:
                        continue
                    idx += 1
                    log.debug("[analysis/ws][%s] ->client chunk#%d len=%d preview=%r",
                              req_id, idx, len(s), s[:CHUNK_PREVIEW_LEN])
                    await sj({"type": "analysis_chunk", "text": s, "local_time": browser_time})
                elif t == "error":
                    err = (item.get("message") or "unknown").strip()
                    log.error("[analysis/ws][%s] generator error: %s", req_id, err)
                    await sj({"type": "analysis_error", "message": err})
        except asyncio.CancelledError:
            # Drain queue briefly to avoid stuck producers
            try:
                with contextlib.suppress(asyncio.TimeoutError):
                    while True:
                        await asyncio.wait_for(q.get(), timeout=QUEUE_DRAIN_TIMEOUT)
                        if q.empty():
                            break
            except Exception:
                pass
            log.info("[analysis/ws][%s] pump_stream cancelled", req_id)
            raise
        except Exception:
            log.exception("[analysis/ws][%s] pump_stream failed", req_id)

    # --------------- Cancellation helper ---------------
    async def _cancel_running(self, reason: str):
        task = getattr(self, "current_task", None)
        if task and not task.done():
            log.info("[analysis/ws] cancelling in-flight task (%s)", reason)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.current_task = None


# Local helper used above
import contextlib  # placed at bottom to keep imports tidy yet explicit
