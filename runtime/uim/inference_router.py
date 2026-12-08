"""Contract-bound GPT/Ollama inference routing and result integrity checks.

Only the inference.chat operation is accepted by the router. Model identifiers
are supplied explicitly in data.model; API credentials remain process-side.
Result verification recomputes SHA-256 and can optionally replay the same request.
A matching replay demonstrates reproducibility, not factual correctness.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from ollama_adapter import OllamaAdapter, OllamaError
from openai_adapter import OpenAIAdapter, OpenAIAdapterError

_ALLOWED_PROVIDERS = {"ollama", "openai"}
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_OUTPUT_CHARS = 32000


class InferenceError(ValueError):
    """Invalid inference contract."""


class InferenceProviderError(RuntimeError):
    """Provider transport, configuration, or response failure."""


def _validate_messages(messages: Any) -> list[dict[str, str]]:
    if not isinstance(messages, list) or not (1 <= len(messages) <= 64):
        raise InferenceError("data.messages must contain 1..64 messages")
    normalized: list[dict[str, str]] = []
    total = 0
    for item in messages:
        if not isinstance(item, dict):
            raise InferenceError("each message must be an object")
        role, content = item.get("role"), item.get("content")
        if role not in {"system", "user", "assistant", "developer"} or not isinstance(content, str):
            raise InferenceError("each message requires a supported role and string content")
        total += len(content)
        normalized.append({"role": role, "content": content})
    if total > 32000:
        raise InferenceError("message content exceeds 32000 characters")
    return normalized


def _validate_provider_model(provider: Any, model: Any) -> tuple[str, str]:
    if provider not in _ALLOWED_PROVIDERS:
        raise InferenceError("provider must be 'ollama' or 'openai'")
    if not isinstance(model, str) or not model.strip() or len(model) > 200:
        raise InferenceError("data.model must be a non-empty model ID up to 200 characters")
    return provider, model.strip()


def _invoke(provider: str, model: str, messages: list[dict[str, str]]) -> dict[str, Any]:
    try:
        if provider == "ollama":
            result = OllamaAdapter().chat(model, messages)
        else:
            result = OpenAIAdapter(model=model).chat(messages)
    except (OllamaError, OpenAIAdapterError) as exc:
        raise InferenceProviderError(str(exc)) from None
    content = result.get("content")
    if not isinstance(content, str) or len(content) > _MAX_OUTPUT_CHARS:
        raise InferenceError("provider returned invalid or oversized text output")
    return {
        "provider": provider,
        "model": result.get("model", model),
        "content": content,
        "output_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "execution_enabled": False,
    }


def chat_contract(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("operation") != "inference.chat":
        raise InferenceError("operation must be exactly 'inference.chat'")
    provider = payload.get("provider")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise InferenceError("data must be an object")
    provider, model = _validate_provider_model(provider, data.get("model"))
    messages = _validate_messages(data.get("messages"))
    return _invoke(provider, model, messages)


def verify_contract(payload: Any) -> dict[str, Any]:
    """Verify an output hash, optionally re-running the exact provider request."""
    if not isinstance(payload, dict) or payload.get("operation") != "inference.chat":
        raise InferenceError("operation must be exactly 'inference.chat'")
    provider = payload.get("provider")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise InferenceError("data must be an object")
    provider, model = _validate_provider_model(provider, data.get("model"))
    expected = data.get("expected_output_sha256")
    if not isinstance(expected, str) or not _HASH_RE.fullmatch(expected):
        raise InferenceError("data.expected_output_sha256 must be a lowercase SHA-256 hex digest")
    mode = data.get("mode", "hash")
    if mode not in {"hash", "replay"}:
        raise InferenceError("data.mode must be 'hash' or 'replay'")

    if mode == "hash":
        output = data.get("output")
        if not isinstance(output, str) or len(output) > _MAX_OUTPUT_CHARS:
            raise InferenceError("data.output must be a string up to 32000 characters")
        observed = hashlib.sha256(output.encode("utf-8")).hexdigest()
        return {
            "mode": "hash",
            "provider": provider,
            "model": model,
            "expected_output_sha256": expected,
            "observed_output_sha256": observed,
            "match": observed == expected,
            "verification_scope": "byte_integrity_only",
            "execution_enabled": False,
        }

    messages = _validate_messages(data.get("messages"))
    replayed = _invoke(provider, model, messages)
    observed = replayed["output_sha256"]
    return {
        "mode": "replay",
        "provider": provider,
        "model": replayed["model"],
        "expected_output_sha256": expected,
        "observed_output_sha256": observed,
        "match": observed == expected,
        "verification_scope": "reproducibility_only",
        "content": replayed["content"],
        "execution_enabled": False,
    }
