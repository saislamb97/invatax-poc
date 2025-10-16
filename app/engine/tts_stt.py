from __future__ import annotations

import os
import re
import json
import mimetypes
import logging
import tempfile
import subprocess
import asyncio
from io import BytesIO
from typing import Optional

from engine.utils import _ensure_supported_audio_format
from core.selectors import get_llm_config

# ============================================================
# Logging Setup
# ============================================================
log = logging.getLogger(__name__)
if not log.handlers:
    logging.basicConfig(level=logging.INFO)

# ============================================================
# Environment Variables
# ============================================================
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
GOOGLE_TTS_CREDS_JSON = os.getenv("GOOGLE_TTS_CREDENTIALS_JSON")
GOOGLE_STT_CREDS_JSON = os.getenv("GOOGLE_STT_CREDENTIALS_JSON")
GOOGLE_CREDS_PATH = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")

# ============================================================
# LLM Config Helpers
# ============================================================
def _active_stt_service(default: str = "openai") -> str:
    cfg = get_llm_config()
    return str(getattr(cfg, "stt_service", default) or default).lower()


def _active_stt_model(default: str = "whisper-1") -> str:
    cfg = get_llm_config()
    return str(getattr(cfg, "stt_model", default) or default)


# ============================================================
# TTS Dispatcher
# ============================================================
def tts_synthesize(sentence: str, service: str, voice_id: str) -> bytes:
    """
    Convert text to speech using the specified service and voice ID.
    """
    sentence, service, voice_id = map(lambda x: (x or "").strip(), (sentence, service, voice_id))

    if not sentence:
        raise ValueError("tts_synthesize: 'sentence' is empty.")
    if not service:
        raise ValueError("tts_synthesize: 'service' is required.")
    if not voice_id:
        raise ValueError("tts_synthesize: 'voice_id' is required.")

    # Allow prefixed identifiers like "google::en-GB-Chirp3-HD-Aoede"
    if "::" in voice_id:
        prefix, raw_id = voice_id.split("::", 1)
        service = prefix.lower()
        voice_id = raw_id.strip()

    try:
        service = service.lower()
        if service == "gtts":
            return _speak_gtts(sentence, voice_id)
        elif service == "elevenlabs":
            return _speak_elevenlabs(sentence, voice_id)
        elif service == "openai":
            return _speak_openai(sentence, voice_id)
        elif service == "google":
            return _speak_google(sentence, voice_id)
        else:
            raise ValueError(f"Unsupported service '{service}'. Must be one of: gtts, elevenlabs, openai, google.")
    except Exception as e:
        log.exception("TTS synthesis failed: service=%s voice_id=%s", service, voice_id)
        raise RuntimeError(f"TTS synthesis failed: {e}") from e


# ============================================================
# gTTS
# ============================================================
def _speak_gtts(sentence: str, voice_id: str) -> bytes:
    from gtts import gTTS

    lang, tld = "en", "com"
    if "@" in voice_id:
        lang, tld = map(str.strip, voice_id.split("@", 1))

    buf = BytesIO()
    gTTS(text=sentence, lang=lang, tld=tld).write_to_fp(buf)
    buf.seek(0)
    return buf.getvalue()


# ============================================================
# ElevenLabs TTS
# ============================================================
def _speak_elevenlabs(sentence: str, voice_id: str) -> bytes:
    if not ELEVENLABS_API_KEY:
        raise RuntimeError("ELEVENLABS_API_KEY is not set.")
    from elevenlabs import ElevenLabs

    model_id = os.getenv("ELEVENLABS_TTS_MODEL", "eleven_multilingual_v2")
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


# ============================================================
# OpenAI TTS
# ============================================================
async def _speak_openai_async(sentence: str, voice_id: str) -> bytes:
    from openai import AsyncOpenAI

    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY is not set.")

    model = os.getenv("OPENAI_TTS_MODEL", "tts-1")
    client = AsyncOpenAI(api_key=OPENAI_API_KEY)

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


def _speak_openai(sentence: str, voice_id: str) -> bytes:
    """Sync wrapper for async OpenAI TTS."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        return asyncio.run_coroutine_threadsafe(_speak_openai_async(sentence, voice_id), loop).result()
    else:
        return asyncio.run(_speak_openai_async(sentence, voice_id))


# ============================================================
# Google Cloud TTS
# ============================================================
def _speak_google(sentence: str, voice_id: str) -> bytes:
    """
    Convert text to speech using Google Cloud Text-to-Speech.
    voice_id example: 'en-GB-Chirp3-HD-Aoede'
    """
    from google.cloud import texttospeech

    if GOOGLE_TTS_CREDS_JSON:
        client = texttospeech.TextToSpeechClient.from_service_account_info(json.loads(GOOGLE_TTS_CREDS_JSON))
    elif GOOGLE_CREDS_PATH and os.path.exists(GOOGLE_CREDS_PATH):
        client = texttospeech.TextToSpeechClient.from_service_account_file(GOOGLE_CREDS_PATH)
    else:
        client = texttospeech.TextToSpeechClient()

    language_code = "-".join(voice_id.split("-")[:2]) if "-" in voice_id else "en-US"

    voice_params = texttospeech.VoiceSelectionParams(
        name=voice_id,
        language_code=language_code,
    )

    audio_config = texttospeech.AudioConfig(audio_encoding=texttospeech.AudioEncoding.MP3)
    synthesis_input = texttospeech.SynthesisInput(text=sentence)

    response = client.synthesize_speech(
        input=synthesis_input,
        voice=voice_params,
        audio_config=audio_config,
    )

    if not response.audio_content:
        raise RuntimeError("No audio returned from Google TTS.")
    return response.audio_content


# ============================================================
# STT Dispatcher
# ============================================================
async def stt_transcribe(file_path: str) -> str:
    """
    Transcribe an audio file to text using the active STT service.
    Always normalizes input (WebM/MP4/etc.) to WAV for compatibility.
    """
    if not os.path.isfile(file_path):
        raise FileNotFoundError(file_path)

    normalized_path = _ensure_supported_audio_format(file_path)

    mime_type = mimetypes.guess_type(normalized_path)[0] or "application/octet-stream"
    file_size = os.path.getsize(normalized_path)
    log.info("[STT] Transcribing file=%s mime=%s size=%dB", normalized_path, mime_type, file_size)

    service = _active_stt_service()
    model = _active_stt_model()

    try:
        if service == "openai":
            return await _transcribe_openai(normalized_path, model)
        elif service == "google":
            return _transcribe_google(normalized_path)
        elif service == "elevenlabs":
            return await _transcribe_elevenlabs(normalized_path, model)
        else:
            raise ValueError(f"Unsupported STT service '{service}'.")
    finally:
        if normalized_path != file_path:
            try:
                os.remove(normalized_path)
            except Exception:
                pass


# ============================================================
# OpenAI STT
# ============================================================
async def _transcribe_openai(file_path: str, model: str) -> str:
    from openai import AsyncOpenAI

    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY is not set.")

    client = AsyncOpenAI(api_key=OPENAI_API_KEY)
    with open(file_path, "rb") as fh:
        result = await client.audio.transcriptions.create(model=model, file=fh)

    text = getattr(result, "text", "").strip()
    return re.sub(r"\s+", " ", text) or "- No Audio -"


# ============================================================
# Google STT
# ============================================================
def _transcribe_google(file_path: str) -> str:
    from google.cloud import speech

    if GOOGLE_STT_CREDS_JSON:
        client = speech.SpeechClient.from_service_account_info(json.loads(GOOGLE_STT_CREDS_JSON))
    elif GOOGLE_CREDS_PATH and os.path.exists(GOOGLE_CREDS_PATH):
        client = speech.SpeechClient.from_service_account_file(GOOGLE_CREDS_PATH)
    else:
        client = speech.SpeechClient()

    with open(file_path, "rb") as fh:
        audio = speech.RecognitionAudio(content=fh.read())

    config = speech.RecognitionConfig(
        encoding=speech.RecognitionConfig.AudioEncoding.ENCODING_UNSPECIFIED,
        language_code="en-US",
        enable_automatic_punctuation=True,
        model="latest_long",
    )

    response = client.recognize(config=config, audio=audio)
    chunks = [alt.transcript for r in response.results for alt in r.alternatives]
    return " ".join(chunks).strip() or "- No Audio -"


# ============================================================
# ElevenLabs STT
# ============================================================
async def _transcribe_elevenlabs(file_path: str, model: str) -> str:
    """
    Transcribe audio using ElevenLabs Speech-to-Text.
    Handles both streaming and non-streaming SDK responses.
    """
    from elevenlabs import ElevenLabs
    import aiofiles
    import inspect

    if not ELEVENLABS_API_KEY:
        raise RuntimeError("ELEVENLABS_API_KEY is not set.")

    client = ElevenLabs(api_key=ELEVENLABS_API_KEY)
    model_id = model or "scribe_v1"

    async with aiofiles.open(file_path, "rb") as f:
        audio_data = await f.read()

    # 🧠 The SDK now returns a model object, not a dict
    result = client.speech_to_text.convert(file=audio_data, model_id=model_id)

    # Handle both streaming generator and direct object
    if inspect.isgenerator(result):
        chunks = []
        for r in result:
            text_piece = getattr(r, "text", None)
            if text_piece:
                chunks.append(text_piece)
        text = " ".join(chunks).strip()
    else:
        # Handle model object or dict
        text = getattr(result, "text", None)
        if text is None and isinstance(result, dict):
            text = result.get("text")

    if not text:
        log.warning("[STT] ElevenLabs returned empty transcript.")
        return "- No Audio -"

    return re.sub(r"\s+", " ", text.strip())
