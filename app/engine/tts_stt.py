from __future__ import annotations

import os
import re
import mimetypes
import logging
from io import BytesIO
from typing import Optional

from core.selectors import get_llm_config

# ----------------------------
# Logging
# ----------------------------
log = logging.getLogger(__name__)
if not log.handlers:
    logging.basicConfig(level=logging.INFO)

# ----------------------------
# Environment
# ----------------------------
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")


# ===============================
# LLM Config Helpers
# ===============================
def _active_tts_model(default: str = "gtts") -> str:
    cfg = get_llm_config()
    return str(getattr(cfg, "tts_model", default) or default)

def _active_stt_service(default: str = "openai") -> str:
    cfg = get_llm_config()
    return str(getattr(cfg, "stt_service", default) or default).lower()

def _active_stt_model(default: str = "whisper-1") -> str:
    cfg = get_llm_config()
    return str(getattr(cfg, "stt_model", default) or default)


# ===============================
# Text-to-Speech (TTS)
# ===============================
def tts_synthesize(sentence: str, service: str, voice_id: str) -> bytes:
    """
    Convert text to speech using the specified service and voice ID.
    """
    sentence = (sentence or "").strip()
    service = (service or "").strip().lower()
    voice_id = (voice_id or "").strip()

    if not sentence:
        raise ValueError("tts_synthesize: 'sentence' is empty.")
    if not service:
        raise ValueError("tts_synthesize: 'service' is required.")
    if not voice_id:
        raise ValueError("tts_synthesize: 'voice_id' is required.")

    # Parse prefixed voice_id (e.g., "gtts::en@com")
    if "::" in voice_id:
        prefix, raw_id = voice_id.split("::", 1)
        service = prefix.lower()
        voice_id = raw_id.strip()

    try:
        if service == "gtts":
            return _speak_gtts(sentence, voice_id)
        elif service == "elevenlabs":
            return _speak_elevenlabs(sentence, voice_id)
        elif service == "openai":
            return _speak_openai(sentence, voice_id)
        else:
            raise ValueError(f"Unsupported service '{service}'. Must be: gtts, elevenlabs, openai.")
    except Exception as e:
        log.exception("TTS synthesis failed: service=%s voice_id=%s", service, voice_id)
        raise RuntimeError(f"TTS synthesis failed: {e}") from e


def _speak_gtts(sentence: str, voice_id: str) -> bytes:
    from gtts import gTTS

    lang, tld = "en", "com"
    if "@" in voice_id:
        lang, tld = map(str.strip, voice_id.split("@", 1))

    buf = BytesIO()
    gTTS(text=sentence, lang=lang, tld=tld).write_to_fp(buf)
    buf.seek(0)
    return buf.getvalue()


def _speak_elevenlabs(sentence: str, voice_id: str) -> bytes:
    if not ELEVENLABS_API_KEY:
        raise RuntimeError("ELEVENLABS_API_KEY is not set.")
    from elevenlabs import ElevenLabs

    model_id = _active_tts_model(default="eleven_multilingual_v2")
    client = ElevenLabs(api_key=ELEVENLABS_API_KEY)

    stream = client.text_to_speech.convert(
        voice_id=voice_id,
        text=sentence,
        model_id=model_id,
    )
    audio = b"".join(stream)
    if not audio:
        raise RuntimeError("No audio returned from ElevenLabs.")
    return audio


def _speak_openai(sentence: str, voice_id: str) -> bytes:
    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY is not set.")
    from openai import AsyncOpenAI
    import asyncio

    model = _active_tts_model(default="openai-tts-1")
    client = AsyncOpenAI(api_key=OPENAI_API_KEY)

    async def _run():
        resp = await client.audio.speech.create(
            model=model,
            voice=voice_id,
            input=sentence,
            response_format="mp3",
        )
        data = getattr(resp, "content", None)
        if data is None and hasattr(resp, "read"):
            data = await resp.read()
        if not data:
            raise RuntimeError("No audio returned from OpenAI TTS.")
        return bytes(data)

    return asyncio.get_event_loop().run_until_complete(_run())


# ===============================
# Speech-to-Text (STT)
# ===============================
async def stt_transcribe(file_path: str) -> str:
    """
    Transcribe audio file to text using active STT service.
    """
    if not os.path.isfile(file_path):
        raise FileNotFoundError(file_path)

    mime_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
    file_size = os.path.getsize(file_path)
    log.info("[STT] file=%s mime=%s size=%dB", file_path, mime_type, file_size)

    service = _active_stt_service()
    model = _active_stt_model()

    if service == "openai":
        return await _transcribe_openai(file_path, model)
    elif service == "google":
        return _transcribe_google(file_path)
    elif service in {"whisper-local", "faster-whisper"}:
        return _transcribe_whisper(file_path, model)
    else:
        raise ValueError(f"Unsupported STT service '{service}'.")


async def _transcribe_openai(file_path: str, model: str) -> str:
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=OPENAI_API_KEY)
    with open(file_path, "rb") as fh:
        result = await client.audio.transcriptions.create(model=model, file=fh)

    text = getattr(result, "text", "").strip()
    return re.sub(r"\s+", " ", text) or "- No Audio -"


def _transcribe_google(file_path: str) -> str:
    from google.cloud import speech

    client = speech.SpeechClient()
    with open(file_path, "rb") as fh:
        audio = speech.RecognitionAudio(content=fh.read())

    config = speech.RecognitionConfig(
        encoding=speech.RecognitionConfig.AudioEncoding.ENCODING_UNSPECIFIED,
        language_code="en-US",
        enable_automatic_punctuation=True,
    )

    resp = client.recognize(config=config, audio=audio)
    chunks = [alt.transcript for r in resp.results for alt in r.alternatives]
    return " ".join(chunks).strip() or "- No Audio -"


def _transcribe_whisper(file_path: str, model: str) -> str:
    from faster_whisper import WhisperModel

    model_name = model or os.getenv("WHISPER_MODEL_NAME", "large-v3")
    compute_type = os.getenv("WHISPER_COMPUTE", "auto")

    w = WhisperModel(model_name, compute_type=compute_type)
    segments, _ = w.transcribe(file_path)

    text = " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", None))
    return re.sub(r"\s+", " ", text or "") or "- No Audio -"
