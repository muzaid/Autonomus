"""Speech provider abstraction.

`browser` providers run entirely in the user's browser (Web Speech API: SpeechRecognition +
speechSynthesis); the server only records which one a session uses. Server-side providers here
use any OpenAI-compatible audio API (POST /audio/transcriptions, POST /audio/speech) and are used
when a browser lacks speech recognition or the workspace prefers server voices.

Audio is processed in memory and never stored.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from nexus.ai.providers import LLMError, LLMTransientError, ProviderNotConfigured
from nexus.core.config import Settings, get_settings

SERVER_VOICES = ["alloy", "echo", "fable", "onyx", "nova", "shimmer"]


@dataclass
class Transcript:
    text: str
    language: str | None = None
    confidence: float | None = None  # most server APIs do not report one


class SpeechToText(Protocol):
    name: str

    def transcribe(self, audio: bytes, mime_type: str, language: str | None = None) -> Transcript: ...


class TextToSpeech(Protocol):
    name: str

    def synthesize(self, text: str, voice: str | None = None) -> tuple[bytes, str]: ...


def _check(r: httpx.Response, what: str) -> None:
    if r.status_code in (401, 403):
        raise ProviderNotConfigured(f"{what} provider rejected the credentials")
    if r.status_code == 429 or r.status_code >= 500:
        raise LLMTransientError(f"{what} provider temporarily unavailable ({r.status_code})")
    if r.status_code >= 400:
        raise LLMError(f"{what} request rejected ({r.status_code})")


class OpenAICompatibleSTT:
    name = "openai_compatible"

    def __init__(self, base_url: str, api_key: str, model: str, http: httpx.Client | None = None):
        self._base, self._model = base_url.rstrip("/"), model
        self._http = http or httpx.Client(timeout=60.0, headers={"Authorization": f"Bearer {api_key}"})

    def transcribe(self, audio: bytes, mime_type: str, language: str | None = None) -> Transcript:
        ext = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/wav": "wav", "audio/mpeg": "mp3", "audio/mp4": "m4a"}.get(
            mime_type.split(";")[0], "webm")
        data: dict[str, Any] = {"model": self._model, "response_format": "json"}
        if language:
            data["language"] = language
        try:
            r = self._http.post(f"{self._base}/audio/transcriptions", data=data,
                                files={"file": (f"speech.{ext}", audio, mime_type)})
        except httpx.HTTPError as exc:
            raise LLMTransientError(f"Speech-to-text connection failed: {type(exc).__name__}") from exc
        _check(r, "Speech-to-text")
        body = r.json()
        return Transcript(text=(body.get("text") or "").strip(), language=body.get("language"))


class OpenAICompatibleTTS:
    name = "openai_compatible"

    def __init__(self, base_url: str, api_key: str, model: str, default_voice: str, http: httpx.Client | None = None):
        self._base, self._model, self._voice = base_url.rstrip("/"), model, default_voice
        self._http = http or httpx.Client(timeout=60.0, headers={"Authorization": f"Bearer {api_key}"})

    def synthesize(self, text: str, voice: str | None = None) -> tuple[bytes, str]:
        try:
            r = self._http.post(f"{self._base}/audio/speech", json={
                "model": self._model, "input": text, "voice": voice or self._voice, "response_format": "mp3"})
        except httpx.HTTPError as exc:
            raise LLMTransientError(f"Text-to-speech connection failed: {type(exc).__name__}") from exc
        _check(r, "Text-to-speech")
        return r.content, r.headers.get("content-type", "audio/mpeg")


def server_audio_configured(s: Settings | None = None) -> bool:
    s = s or get_settings()
    return bool(s.openai_api_key)


def get_stt(s: Settings | None = None) -> SpeechToText:
    s = s or get_settings()
    if not server_audio_configured(s):
        raise ProviderNotConfigured("Server speech-to-text needs NEXUS_OPENAI_API_KEY (or use the browser provider)")
    return OpenAICompatibleSTT(s.openai_base_url or "https://api.openai.com/v1", s.openai_api_key, s.voice_stt_model)


def get_tts(s: Settings | None = None) -> TextToSpeech:
    s = s or get_settings()
    if not server_audio_configured(s):
        raise ProviderNotConfigured("Server text-to-speech needs NEXUS_OPENAI_API_KEY (or use the browser provider)")
    return OpenAICompatibleTTS(s.openai_base_url or "https://api.openai.com/v1", s.openai_api_key, s.voice_tts_model,
                               s.voice_default)
