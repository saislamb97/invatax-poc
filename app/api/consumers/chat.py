# api/consumers/chat.py
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs

from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings

from agent.selectors import get_agent
from engine.rag import Rag
from engine.tts_stt import stt_transcribe, tts_synthesize
from api.utils import sanitize_and_verbalize_text, _normalize_lang

logger = logging.getLogger(__name__)

AUDIO_DIR = settings.AUDIO_DIR
MAX_CONCURRENT_TTS = 8


def _fmt_local(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _sentencize(text: str) -> List[str]:
    parts = re.split(r'(?<=[.!?])\s+', (text or "").strip())
    return [p.strip() for p in parts if p.strip()]


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("utf-8")


class ChatConsumer(AsyncJsonWebsocketConsumer):
    """
    WS consumer for real-time agent chat: streams text and optional TTS,
    persists chat via engine.Rag, and mirrors engine's event protocol.
    """

    # -------------------------
    # Lifecycle
    # -------------------------
    async def connect(self):
        qs = parse_qs((self.scope.get("query_string") or b"").decode("utf-8"))
        self.visitor_id: Optional[str] = (qs.get("visitor_id") or [None])[0]
        self.bot_id: Optional[str] = (qs.get("bot_id") or [None])[0]
        self.website_language: str = (qs.get("website_language") or ["en"])[0]

        if not self.visitor_id or not self.bot_id:
            logger.warning("[ws] missing bot_id or visitor_id")
            await self.close(code=4000)
            return

        # Resolve agent
        self.agent = await sync_to_async(get_agent)(self.bot_id)
        if not self.agent:
            logger.warning("[ws] no active agent for bot_id=%s", self.bot_id)
            await self.close(code=4004)
            return

        # IDs & state
        self.user_id = self.agent.user_id
        self.agent_id = self.agent.id
        self.group_name = f"chat_{self.bot_id}_{self.visitor_id}"

        self.current_task: Optional[asyncio.Task] = None
        self.tts_enabled: bool = True
        self.stop_audio_flag: bool = False
        self.tts_tasks: set[asyncio.Task] = set()
        self.tts_sem = asyncio.Semaphore(MAX_CONCURRENT_TTS)

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self.send_json({"type": "connected", "bot_id": self.bot_id, "visitor_id": self.visitor_id})

        logger.info(
            "[ws] connected bot=%s visitor=%s user=%s agent=%s",
            self.bot_id, self.visitor_id, self.user_id, self.agent_id
        )

    async def disconnect(self, close_code):
        # await self._cancel_running("disconnect")

        # # Stop all TTS tasks
        # for t in list(self.tts_tasks):
        #     t.cancel()
        # self.tts_tasks.clear()

        # # Remove from group if set
        # if getattr(self, "group_name", None):
        #     await self.channel_layer.group_discard(self.group_name, self.channel_name)

        # logger.info(
        #     "[chat/ws] Disconnected bot_id=%s visitor_id=%s (code=%s). "
        #     "Any running generation was cancelled and TTS tasks were cleaned up.",
        #     self.bot_id,
        #     self.visitor_id,
        #     close_code,
        # )

        logger.info(
            "[chat/ws] bot_id=%s visitor_id=%s disconnected (code=%s). "
            "Any ongoing chat generation continues in the background.",
            self.bot_id,
            self.visitor_id,
            close_code,
        )

    # -------------------------
    # Incoming messages
    # -------------------------
    async def receive_json(self, content, **kwargs):
        try:
            mtype = content.get("type")
            if mtype == "user_interacted":
                await self._handle_user_interaction()
            elif mtype == "text_query":
                await self._handle_text_query(content)
            elif mtype == "audio_query":
                await self._handle_audio_query(content)
            elif mtype == "stop_audio":
                await self._handle_stop_audio()
            elif mtype == "ping":
                await self.send_json({"type": "pong"})
            else:
                await self.send_json({"type": "error", "message": f"Unknown type: {mtype}"})
        except Exception:
            logger.exception("[ws] receive_json error")
            await self.send_json({"type": "error", "message": "Internal error"})

    # -------------------------
    # Handlers
    # -------------------------
    async def _handle_user_interaction(self):
        """
        Send welcome text sentence-by-sentence (with optional TTS).
        """
        welcome = (self.agent.welcome or "").strip()
        if not welcome:
            return
        for sentence in _sentencize(welcome):
            await self.send_json({"type": "text_response", "text": sentence, "local_time": _fmt_local(datetime.now())})
            if self.tts_enabled and not self.stop_audio_flag:
                task = asyncio.create_task(self._send_tts_with_sem(sentence))
                self.tts_tasks.add(task)
                task.add_done_callback(lambda t: self.tts_tasks.discard(t))

    async def _handle_text_query(self, data: Dict[str, Any]):
        """
        Core text entrypoint: streams generated text to the client and enqueues TTS.
        """
        text = (data.get("text") or "").strip()
        browser_time = data.get("local_time") or _fmt_local(datetime.now())
        mute_audio = data.get("muteAudio", False)
        if isinstance(mute_audio, str):
            mute_audio = mute_audio.strip().lower() == "true"

        self.tts_enabled = not mute_audio
        self.stop_audio_flag = False

        if not text:
            return

        req_id = uuid.uuid4().hex[:8]
        logger.info("[ws][%s] text_query (len=%d) preview=%r", req_id, len(text), text)

        await self.send_json({"type": "text_query", "text": text, "local_time": browser_time})
        await self._cancel_running("pre_new_request")

        async def run():
            try:
                await self.send_json({"type": "response_start"})
                q: asyncio.Queue = asyncio.Queue()
                rag = Rag(queue=q, do_retrieval=True, persist=True)

                # Pump streaming chunks in parallel
                pump_task = asyncio.create_task(self._pump_queue(q, browser_time, req_id))

                payload = await rag.run(
                    user_id=self.user_id,
                    agent_id=self.agent_id,
                    query=text,
                    visitor_id=self.visitor_id,
                    bot_id=self.bot_id,
                )

                # Drain stream before finishing
                try:
                    await pump_task
                except asyncio.CancelledError:
                    pass

                answer = payload.get("answer", "") or ""
                logger.info("[ws][%s] final answer len=%d preview=%r", req_id, len(answer), answer)
                logger.debug("[ws][%s] final answer FULL >>> %s", req_id, answer)

                await self.send_json({
                    "type": "response_done",
                    # "answer":  answer,  # full answer can be very long
                    "visitor_id": payload.get("visitor_id", "") or "",
                    "timings": payload.get("timings", {}) or {},
                })
            except asyncio.CancelledError:
                logger.info("[ws][%s] run cancelled", req_id)
                await self.send_json({"type": "cancelled"})
                raise
            except Exception:
                logger.exception("[ws][%s] rag failed", req_id)
                await self.send_json({"type": "error", "message": "Generation failed"})
            finally:
                try:
                    await self.send_json({"type": "response_ended"})
                except Exception:
                    pass
                self.current_task = None
                logger.debug("[ws][%s] run finished", req_id)

        self.current_task = asyncio.create_task(run())

    async def _pump_queue(self, q: asyncio.Queue, browser_time: str, req_id: str):
        """
        Forward sentences from Rag to the client + (optionally) TTS.
        Detailed logs before sending to client and before TTS enqueue.
        """
        try:
            chunk_idx = 0
            sj = self.send_json  # local ref tiny perf
            while True:
                item = await q.get()
                if item is None:
                    logger.debug("[ws][%s] stream closed by producer", req_id)
                    break

                if isinstance(item, dict) and item.get("type") == "text_response":
                    s = (item.get("text") or "").strip()
                    if not s:
                        logger.debug("[ws][%s] empty text_response chunk skipped", req_id)
                        continue

                    chunk_idx += 1
                    logger.debug("[ws][%s] ->client chunk#%d len=%d preview=%r", req_id, chunk_idx, len(s), s)
                    await sj({"type": "text_response", "text": s, "local_time": browser_time})

                    if self.tts_enabled and not self.stop_audio_flag:
                        logger.info("[ws][%s] TTS enqueue chunk#%d len=%d preview=%r", req_id, chunk_idx, len(s), s)
                        task = asyncio.create_task(self._send_tts_with_sem(s))
                        self.tts_tasks.add(task)

                        def _on_tts_done(t: asyncio.Task):
                            self.tts_tasks.discard(t)
                            if t.cancelled():
                                logger.info("[ws][%s] TTS task cancelled", req_id)
                                return
                            err = t.exception()
                            if err:
                                logger.warning("[ws][%s] TTS task error: %s", req_id, err)
                            else:
                                logger.debug("[ws][%s] TTS task completed", req_id)

                        task.add_done_callback(_on_tts_done)
                    else:
                        logger.debug("[ws][%s] TTS skipped (enabled=%s stop_flag=%s)",
                                     req_id, self.tts_enabled, self.stop_audio_flag)

                elif isinstance(item, dict) and item.get("type") == "error":
                    err = item.get("message", "unknown")
                    logger.error("[ws][%s] generator error: %s", req_id, err)
                    await sj({"type": "error", "message": err})
        except asyncio.CancelledError:
            logger.info("[ws][%s] pump_queue cancelled", req_id)
            raise
        except Exception:
            logger.exception("[ws][%s] pump_queue failed", req_id)

    async def _handle_audio_query(self, data: Dict[str, Any]):
        """
        Accept base64 audio, transcribe, then re-route as text query.
        """
        b64 = data.get("audio")
        if not b64:
            await self.send_json({"type": "error", "message": "No audio provided"})
            return

        mute_audio = data.get("muteAudio", False)
        if isinstance(mute_audio, str):
            mute_audio = mute_audio.strip().lower() == "true"
        self.tts_enabled = not mute_audio

        fmt = (data.get("format") or "").lower()
        ext = "webm"
        if "mp4" in fmt:
            ext = "mp4"
        elif "ogg" in fmt:
            ext = "ogg"

        safe_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = f"audio_{self.visitor_id}_{safe_ts}.{ext}"
        fpath = os.path.join(AUDIO_DIR, fname)

        try:
            payload = base64.b64decode(b64, validate=False)
            os.makedirs(AUDIO_DIR, exist_ok=True)
            with open(fpath, "wb") as fh:
                fh.write(payload)

            transcript = await stt_transcribe(fpath)
            now_str = _fmt_local(datetime.now())

            logger.info("[ws] transcribed audio len=%d preview=%r", len(transcript or ""), (transcript or ""))

            await self._handle_text_query({"text": transcript, "local_time": now_str, "muteAudio": mute_audio})
        except Exception:
            logger.exception("[ws] audio handling failed")
            await self.send_json({"type": "error", "message": "Audio processing failed"})
        finally:
            try:
                if os.path.exists(fpath):
                    os.remove(fpath)
            except Exception:
                pass

    async def _handle_stop_audio(self):
        """
        Stop any in-flight TTS and current generation.
        """
        self.stop_audio_flag = True
        self.tts_enabled = False
        for t in list(self.tts_tasks):
            t.cancel()
        self.tts_tasks.clear()
        await self._cancel_running("stop_audio")
        await self.send_json({"type": "stop_audio", "stop_audio": True})
        logger.info("[ws] stop_audio processed")

    # -------------------------
    # TTS helpers
    # -------------------------
    async def _send_tts_with_sem(self, sentence: str):
        """
        Wrapper that bounds concurrency with a semaphore to avoid flooding.
        """
        await self.tts_sem.acquire()
        try:
            await self._send_tts(sentence)
        finally:
            self.tts_sem.release()

    async def _send_tts(self, sentence: str):
        """
        Generate TTS audio for a single sentence and stream to client.
        """
        try:
            if not sentence or not self.tts_enabled or self.stop_audio_flag:
                return
            lang = _normalize_lang(self.website_language)
            cleaned_sentence = await sync_to_async(sanitize_and_verbalize_text)(sentence, lang=lang)
            if not cleaned_sentence.strip():
                return

            v = getattr(self.agent, "voice", None)
            audio = await sync_to_async(tts_synthesize)(cleaned_sentence, v.service, v.voice_id)

            if not self.tts_enabled or self.stop_audio_flag:
                return
            await self.send_json({"type": "audio_response", "audio": _b64(audio)})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("[ws] TTS failed: %s", e)

    # -------------------------
    # Cancellation
    # -------------------------
    async def _cancel_running(self, reason: str):
        task = getattr(self, "current_task", None)
        if task and not task.done():
            logger.info("[ws] cancelling in-flight task (%s)", reason)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.current_task = None
