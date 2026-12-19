"""Provider-independent LLM interface.

Every agent talks to a `LLMProvider`. Adapters:
  * AnthropicProvider        - official `anthropic` SDK (default: claude-opus-5-5)
  * OpenAICompatibleProvider - any server exposing POST {base_url}/chat/completions
  * local                    - an OpenAI-compatible local server (Ollama, LM Studio, vLLM...)

There is deliberately no "mock" provider in application code: when nothing is configured the
system raises ProviderNotConfigured and the UI shows a configuration message instead of
pretending to answer. Tests inject their own provider through `set_provider_factory`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from nexus.core.config import Settings, get_settings

log = logging.getLogger("nexus.llm")

Role = Literal["user", "assistant"]


@dataclass
class LLMMessage:
    role: Role
    content: str


@dataclass
class LLMRequest:
    system: str
    messages: list[LLMMessage]
    max_tokens: int = 16000
    # JSON Schema the response must satisfy (structured output). None = free text.
    json_schema: dict[str, Any] | None = None
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    model: str | None = None  # per-agent override
    timeout_seconds: float = 120.0


@dataclass
class LLMResult:
    text: str
    model: str
    provider: str
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str | None = None
    data: Any = None  # parsed JSON when json_schema was requested
    raw_id: str | None = None


@dataclass
class StreamChunk:
    text: str = ""
    done: bool = False
    result: LLMResult | None = None


class LLMError(RuntimeError):
    """Base class. `retryable` tells the task engine whether a retry may help."""

    retryable = False


class ProviderNotConfigured(LLMError):
    pass


class LLMRefusal(LLMError):
    pass


class LLMTransientError(LLMError):
    retryable = True


class LLMOutputInvalid(LLMError):
    retryable = True


class LLMProvider(Protocol):
    name: str
    default_model: str

    def generate(self, req: LLMRequest) -> LLMResult: ...

    def stream(self, req: LLMRequest) -> Iterator[StreamChunk]: ...


def _parse_json(text: str, req: LLMRequest) -> Any:
    if req.json_schema is None:
        return None
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.strip("`")
        candidate = candidate.split("\n", 1)[1] if "\n" in candidate else candidate
    try:
        return json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise LLMOutputInvalid(f"Model returned invalid JSON: {exc.msg}") from exc


# --------------------------------------------------------------------------- Anthropic


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None, default_model: str, *, client: Any = None):
        import anthropic

        self._anthropic = anthropic
        self.default_model = default_model
        self._client = client or anthropic.Anthropic(api_key=api_key, max_retries=2)

    def _params(self, req: LLMRequest) -> dict[str, Any]:
        output_config: dict[str, Any] = {}
        if req.effort:
            output_config["effort"] = req.effort
        if req.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": req.json_schema}
        params: dict[str, Any] = {
            "model": req.model or self.default_model,
            "max_tokens": req.max_tokens,
            "system": req.system,
            "messages": [{"role": m.role, "content": m.content} for m in req.messages],
            # Server-side refusal fallback: if a safety classifier declines, the API reroutes.
            "betas": ["server-side-fallback-2026-07-01"],
            "fallbacks": "default",
        }
        if output_config:
            params["output_config"] = output_config
        return params

    def _translate(self, exc: Exception) -> LLMError:
        a = self._anthropic
        if isinstance(exc, a.AuthenticationError | a.PermissionDeniedError):
            return ProviderNotConfigured("Anthropic rejected the API key (check NEXUS_ANTHROPIC_API_KEY)")
        if isinstance(exc, a.RateLimitError | a.APIConnectionError | a.APITimeoutError):
            return LLMTransientError(f"Anthropic temporarily unavailable: {type(exc).__name__}")
        if isinstance(exc, a.APIStatusError):
            if exc.status_code >= 500:
                return LLMTransientError(f"Anthropic server error {exc.status_code}")
            return LLMError(f"Anthropic request rejected ({exc.status_code}): {exc.message}")
        return LLMError(f"Anthropic error: {type(exc).__name__}")

    def _result(self, msg: Any, req: LLMRequest) -> LLMResult:
        if msg.stop_reason == "refusal":
            raise LLMRefusal("The model declined this request")
        text = "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
        if msg.stop_reason == "max_tokens" and req.json_schema is not None:
            raise LLMOutputInvalid("Response truncated at max_tokens")
        return LLMResult(
            text=text,
            model=msg.model,
            provider=self.name,
            input_tokens=getattr(msg.usage, "input_tokens", 0) or 0,
            output_tokens=getattr(msg.usage, "output_tokens", 0) or 0,
            stop_reason=msg.stop_reason,
            data=_parse_json(text, req),
            raw_id=getattr(msg, "id", None),
        )

    def generate(self, req: LLMRequest) -> LLMResult:
        # Streaming under the hood avoids HTTP timeouts on long outputs.
        try:
            client = self._client.with_options(timeout=req.timeout_seconds)
            with client.beta.messages.stream(**self._params(req)) as s:
                msg = s.get_final_message()
        except self._anthropic.AnthropicError as exc:
            raise self._translate(exc) from exc
        return self._result(msg, req)

    def stream(self, req: LLMRequest) -> Iterator[StreamChunk]:
        try:
            client = self._client.with_options(timeout=req.timeout_seconds)
            with client.beta.messages.stream(**self._params(req)) as s:
                for text in s.text_stream:
                    yield StreamChunk(text=text)
                msg = s.get_final_message()
        except self._anthropic.AnthropicError as exc:
            raise self._translate(exc) from exc
        yield StreamChunk(done=True, result=self._result(msg, req))


# --------------------------------------------------------------------------- OpenAI-compatible


class OpenAICompatibleProvider:
    """Generic /chat/completions adapter (OpenAI, Azure-compatible gateways, Ollama, vLLM...)."""

    def __init__(self, *, name: str, base_url: str, api_key: str | None, default_model: str, http: Any = None):
        import httpx

        self.name = name
        self.default_model = default_model
        self._base = base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = http or httpx.Client(headers=headers, timeout=120.0)
        self._httpx = httpx

    def _body(self, req: LLMRequest, stream: bool) -> dict[str, Any]:
        system = req.system
        if req.json_schema is not None:
            system += "\n\nRespond with only a JSON object matching this JSON Schema:\n" + json.dumps(req.json_schema)
        body: dict[str, Any] = {
            "model": req.model or self.default_model,
            "max_tokens": req.max_tokens,
            "messages": [{"role": "system", "content": system}]
            + [{"role": m.role, "content": m.content} for m in req.messages],
            "stream": stream,
        }
        if req.json_schema is not None:
            body["response_format"] = {"type": "json_object"}
        return body

    def _check(self, r: Any) -> None:
        if r.status_code in (401, 403):
            raise ProviderNotConfigured(f"{self.name} rejected the credentials ({r.status_code})")
        if r.status_code == 429 or r.status_code >= 500:
            raise LLMTransientError(f"{self.name} temporarily unavailable ({r.status_code})")
        if r.status_code >= 400:
            raise LLMError(f"{self.name} request rejected ({r.status_code})")

    def generate(self, req: LLMRequest) -> LLMResult:
        try:
            r = self._http.post(f"{self._base}/chat/completions", json=self._body(req, False), timeout=req.timeout_seconds)
        except self._httpx.HTTPError as exc:
            raise LLMTransientError(f"{self.name} connection failed: {type(exc).__name__}") from exc
        self._check(r)
        data = r.json()
        choice = data["choices"][0]
        text = choice["message"].get("content") or ""
        usage = data.get("usage") or {}
        return LLMResult(
            text=text,
            model=data.get("model", req.model or self.default_model),
            provider=self.name,
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
            stop_reason=choice.get("finish_reason"),
            data=_parse_json(text, req),
            raw_id=data.get("id"),
        )

    def stream(self, req: LLMRequest) -> Iterator[StreamChunk]:
        parts: list[str] = []
        model = req.model or self.default_model
        try:
            with self._http.stream(
                "POST", f"{self._base}/chat/completions", json=self._body(req, True), timeout=req.timeout_seconds
            ) as r:
                if r.status_code >= 400:
                    r.read()
                    self._check(r)
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    evt = json.loads(payload)
                    model = evt.get("model", model)
                    delta = (evt.get("choices") or [{}])[0].get("delta", {}).get("content")
                    if delta:
                        parts.append(delta)
                        yield StreamChunk(text=delta)
        except self._httpx.HTTPError as exc:
            raise LLMTransientError(f"{self.name} connection failed: {type(exc).__name__}") from exc
        text = "".join(parts)
        yield StreamChunk(
            done=True,
            result=LLMResult(text=text, model=model, provider=self.name, data=_parse_json(text, req)),
        )


# --------------------------------------------------------------------------- factory

ProviderName = Literal["anthropic", "openai_compatible", "local"]


def configured_providers(s: Settings) -> list[str]:
    out = []
    if s.anthropic_api_key:
        out.append("anthropic")
    if s.openai_api_key:
        out.append("openai_compatible")
    if s.local_model_base_url:
        out.append("local")
    return out


def build_provider(name: str | None = None, s: Settings | None = None) -> LLMProvider:
    s = s or get_settings()
    choice = name or s.llm_provider
    if choice == "auto":
        available = configured_providers(s)
        if not available:
            raise ProviderNotConfigured(
                "No AI provider is configured. Set NEXUS_ANTHROPIC_API_KEY (or an OpenAI-compatible / "
                "local provider) and restart the API."
            )
        choice = available[0]
    if choice == "anthropic":
        if not s.anthropic_api_key:
            raise ProviderNotConfigured("NEXUS_ANTHROPIC_API_KEY is not set")
        return AnthropicProvider(s.anthropic_api_key, s.anthropic_model)
    if choice == "openai_compatible":
        if not s.openai_api_key:
            raise ProviderNotConfigured("NEXUS_OPENAI_API_KEY is not set")
        return OpenAICompatibleProvider(
            name="openai_compatible",
            base_url=s.openai_base_url or "https://api.openai.com/v1",
            api_key=s.openai_api_key,
            default_model=s.openai_model,
        )
    if choice == "local":
        if not s.local_model_base_url:
            raise ProviderNotConfigured("NEXUS_LOCAL_MODEL_BASE_URL is not set")
        return OpenAICompatibleProvider(
            name="local", base_url=s.local_model_base_url, api_key=None, default_model=s.local_model
        )
    raise ProviderNotConfigured(f"Unknown provider {choice!r}")


_factory: Callable[[str | None], LLMProvider] = build_provider


def get_provider(name: str | None = None) -> LLMProvider:
    return _factory(name)


def set_provider_factory(factory: Callable[[str | None], LLMProvider] | None) -> None:
    """Test hook. Pass None to restore the real factory."""
    global _factory
    _factory = factory or build_provider


@dataclass
class ProviderStatus:
    configured: list[str] = field(default_factory=list)
    active: str | None = None
    default_model: str | None = None
