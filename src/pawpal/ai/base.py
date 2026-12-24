"""Provider-neutral AI client boundary and defensive JSON parsing.

Every provider client (``pawpal.ai.anthropic_client``, ``pawpal.ai.gemini``)
implements the ``AIClient`` protocol defined here and shares the same
guardrails:

* prompts are serialized by ``serialize_prompt_payload`` which refuses
  non-JSON data and refuses to send the API key anywhere in a prompt;
* SDK failures are converted by ``safe_request_error`` into short,
  credential-free messages;
* raw model output is accepted only through ``parse_model_json_object``.

Centralizing these prevents the agents (and the providers) from silently
accepting different formats or leaking different details. Provider SDKs are
imported lazily inside each client's ``__init__`` so importing PawPal never
requires AI configuration.
"""

from __future__ import annotations

import json
import math
import re
import threading
from dataclasses import dataclass
from typing import Any, Protocol

MAX_MODEL_RESPONSE_CHARS = 100_000
MAX_JSON_DEPTH = 30
MAX_JSON_NODES = 10_000

# Only a complete, surrounding JSON fence is removable. A language other than
# JSON, missing closing fence, or prose around a fence is rejected.
_JSON_FENCE_PATTERN = re.compile(
    r"\A```(?:json)?[ \t]*\r?\n(?P<body>[\s\S]*?)\r?\n```[ \t]*\Z",
    flags=re.IGNORECASE,
)

def select_model_name(
    explicit_model: str | None,
    environment_model: object,
    *,
    pattern: re.Pattern[str],
    default: str,
    provider_label: str,
    strip_prefix: str | None = None,
) -> tuple[str, str | None]:
    """Return a valid model ID for one provider and an optional configuration warning.

    An explicitly supplied model is a programmer-controlled value, so an
    invalid value raises immediately. An invalid environment value is treated
    as recoverable configuration drift: the client falls back to the known
    project default and exposes a warning for Streamlit to display. This keeps
    normal PawPal+ usable and prevents a malformed model label from reaching
    the SDK as a 400 request.
    """
    if explicit_model is not None:
        if not isinstance(explicit_model, str) or not explicit_model.strip():
            raise AIConfigError(f"model_name must be a non-empty {provider_label} model ID.")
        candidate = explicit_model.strip()
        source = "explicit"
    else:
        candidate = environment_model.strip() if isinstance(environment_model, str) else ""
        source = "environment"

    if not candidate:
        return default, None

    normalized = candidate
    if strip_prefix and normalized.lower().startswith(strip_prefix):
        normalized = normalized[len(strip_prefix):]

    if pattern.fullmatch(normalized):
        return normalized.lower(), None

    if source == "explicit":
        raise AIConfigError(
            f"model_name must be a {provider_label} model ID such as '{default}'."
        )

    return (
        default,
        f"PAWPAL_MODEL_NAME was not a valid {provider_label} model ID, so PawPal "
        f"Sentinel is using the safe default '{default}'.",
    )


def safe_request_error(
    exc: Exception,
    *,
    secret: str | None = None,
    provider_label: str = "AI",
    key_env_var: str = "API key",
    default_model: str = "",
) -> str:
    """Classify an SDK failure while removing any exposed credential.

    The raw third-party exception is never returned to the caller. When the
    configured API key appears in that exception, the user-facing message
    includes a ``[REDACTED]`` marker so tests and logs can verify that secret
    removal occurred without exposing the credential or surrounding SDK text.
    """
    raw_text = str(exc)
    secret_was_present = bool(secret and secret in raw_text)

    # Redact before inspecting the message so no later branch accidentally
    # works with the literal credential value.
    sanitized_text = _redact_secret(raw_text, secret)
    normalized_text = sanitized_text.lower()
    error_type = type(exc).__name__

    if any(
        token in normalized_text
        for token in ("timed out", "timeout", "deadline exceeded")
    ):
        message = "The AI request timed out. Try the review again in a moment."
    elif "unexpected model name format" in normalized_text or (
        "invalid_argument" in normalized_text and "model" in normalized_text
    ):
        example = f" such as '{default_model}'" if default_model else ""
        message = (
            f"The configured {provider_label} model name is invalid. Set "
            f"PAWPAL_MODEL_NAME to a model ID{example}, or leave it blank "
            "to use the default."
        )
    elif any(
        token in normalized_text
        for token in ("429", "resource_exhausted", "rate limit")
    ):
        message = "The AI service rate limit was reached. Try again later."
    elif any(
        token in normalized_text
        for token in ("401", "403", "unauthorized", "permission_denied")
    ):
        message = (
            "The AI request was not authorized. "
            f"Verify {key_env_var} and {provider_label} model access."
        )
    elif any(
        token in normalized_text
        for token in ("connection", "network", "dns", "unavailable")
    ):
        message = (
            "The AI service could not be reached. "
            "Check the connection and try again."
        )
    else:
        message = f"The AI request failed safely ({error_type})."

    if secret_was_present:
        message += " Sensitive credential data was removed: [REDACTED]."

    return message


class AIConfigError(RuntimeError):
    """Raised when the AI client is missing configuration or cannot run safely."""


class AIResponseParseError(ValueError):
    """Raised when raw model output is not one strict JSON object."""


class AIClient(Protocol):
    """Anything that can turn (system prompt, JSON payload) into raw JSON output."""

    def generate_json(
        self,
        system_prompt: str,
        user_payload: dict,
        *,
        json_schema: dict[str, Any] | None = None,
    ) -> object:
        """Return a raw JSON-like response for strict parsing by the caller.

        ``json_schema`` asks the provider for native structured output in that
        shape. Clients that cannot enforce it may ignore it; callers always
        re-validate the result locally either way.
        """
        ...


@dataclass(frozen=True)
class CallMetadata:
    """Observability record for one provider call (never contains prompt text)."""

    provider: str
    model: str
    latency_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    request_id: str | None = None
    stop_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "latency_ms": self.latency_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "request_id": self.request_id,
            "stop_reason": self.stop_reason,
        }


class ThreadLocalLastCall:
    """Gives a client a per-thread ``last_call``.

    The app shares one client across every visitor's session, and Streamlit
    runs each session in its own thread. A plain attribute would let one
    user's concurrent call overwrite ``last_call`` before another user's
    review read it, mixing their call records.
    """

    @property
    def last_call(self) -> CallMetadata | None:
        return getattr(self._last_call_local(), "value", None)

    @last_call.setter
    def last_call(self, value: CallMetadata | None) -> None:
        self._last_call_local().value = value

    def _last_call_local(self) -> threading.local:
        local = self.__dict__.get("_last_call_store")
        if local is None:
            local = self.__dict__.setdefault("_last_call_store", threading.local())
        return local


def serialize_prompt_payload(
    system_prompt: object,
    user_payload: object,
    *,
    secret: str | None,
) -> str:
    """Validate a prompt pair and return the compact JSON payload text.

    Shared by every provider so they all enforce the same contract: a
    non-empty system prompt, a JSON-serializable dict payload with finite
    numbers, and the API key never present in either.
    """
    if not isinstance(system_prompt, str) or not system_prompt.strip():
        raise ValueError("system_prompt must be a non-empty string.")
    if not isinstance(user_payload, dict):
        raise TypeError("user_payload must be a dictionary.")

    try:
        payload_text = json.dumps(
            user_payload,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        raise ValueError(
            "user_payload must contain only JSON-serializable finite values."
        ) from None

    # Defense in depth for the explicit secret-handling contract.
    if secret and (secret in system_prompt or secret in payload_text):
        raise ValueError("The API key must never be included in an AI prompt payload.")
    return payload_text


def _redact_secret(text: str, secret: str | None) -> str:
    """Strip a literal secret value from an error before logging or display."""
    if not secret or not text:
        return text
    return text.replace(secret, "[REDACTED]")


def _raise_invalid_constant(value: str) -> None:
    raise AIResponseParseError(
        f"AI response contains non-standard numeric value '{value}'."
    )


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise AIResponseParseError(
                f"AI response contains duplicate JSON key '{key}'."
            )
        result[key] = value
    return result


def _validate_json_tree(value: object) -> None:
    """Validate an already-decoded value is bounded, finite, JSON-compatible data."""
    nodes_seen = 0
    total_text_chars = 0
    stack: list[tuple[object, int]] = [(value, 0)]

    while stack:
        current, depth = stack.pop()
        nodes_seen += 1
        if nodes_seen > MAX_JSON_NODES:
            raise AIResponseParseError(
                f"AI response exceeds the maximum of {MAX_JSON_NODES} JSON values."
            )
        if depth > MAX_JSON_DEPTH:
            raise AIResponseParseError(
                f"AI response exceeds the maximum JSON depth of {MAX_JSON_DEPTH}."
            )

        if current is None or isinstance(current, (bool, int)):
            continue
        if isinstance(current, float):
            if not math.isfinite(current):
                raise AIResponseParseError(
                    "AI response contains a non-finite numeric value."
                )
            continue
        if isinstance(current, str):
            total_text_chars += len(current)
            if total_text_chars > MAX_MODEL_RESPONSE_CHARS:
                raise AIResponseParseError(
                    "AI response text content exceeds the safe size limit."
                )
            continue
        if isinstance(current, list):
            stack.extend((item, depth + 1) for item in current)
            continue
        if isinstance(current, dict):
            for key, child in current.items():
                if not isinstance(key, str):
                    raise AIResponseParseError(
                        "AI response JSON object keys must be strings."
                    )
                total_text_chars += len(key)
                stack.append((child, depth + 1))
            if total_text_chars > MAX_MODEL_RESPONSE_CHARS:
                raise AIResponseParseError(
                    "AI response text content exceeds the safe size limit."
                )
            continue

        raise AIResponseParseError(
            "AI response contains a non-JSON value of type "
            f"{type(current).__name__}."
        )


def parse_model_json_object(raw_response: object) -> dict[str, Any]:
    """Return one strict JSON object from a model response.

    Accepted forms:
    - an already-decoded Python ``dict`` containing only JSON-compatible data;
    - a plain JSON object string;
    - a JSON object wrapped by one complete `````json`` or ````` `` fence.

    Prose before or after JSON, unsupported fence languages, arrays, null,
    duplicate keys, NaN/Infinity, excessive size/depth, and malformed JSON are
    rejected. This function never uses ``eval`` and never attempts to repair
    model text beyond removing a known surrounding fence.
    """
    if isinstance(raw_response, dict):
        _validate_json_tree(raw_response)
        return raw_response

    if not isinstance(raw_response, str):
        raise AIResponseParseError(
            "AI response must be a JSON object or JSON string, got "
            f"{type(raw_response).__name__}."
        )

    text = raw_response.strip()
    if not text:
        raise AIResponseParseError("AI response was empty.")
    if len(text) > MAX_MODEL_RESPONSE_CHARS:
        raise AIResponseParseError(
            f"AI response exceeds the maximum length of {MAX_MODEL_RESPONSE_CHARS} characters."
        )

    if text.startswith("```"):
        match = _JSON_FENCE_PATTERN.fullmatch(text)
        if match is None:
            raise AIResponseParseError(
                "AI response used an unsupported or incomplete code fence."
            )
        text = match.group("body").strip()
        if not text:
            raise AIResponseParseError("AI response JSON fence was empty.")

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=_raise_invalid_constant,
        )
    except AIResponseParseError:
        raise
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise AIResponseParseError(
            f"AI response is not valid standalone JSON ({type(exc).__name__})."
        ) from None

    if not isinstance(parsed, dict):
        raise AIResponseParseError(
            f"AI response root must be a JSON object, got {type(parsed).__name__}."
        )

    _validate_json_tree(parsed)
    return parsed


class FakeAIClient:
    """Deterministic test client that returns one canned raw response."""

    def __init__(self, response: object):
        self.response = response
        self.calls: list[tuple[str, dict]] = []

    def generate_json(
        self,
        system_prompt: str,
        user_payload: dict,
        *,
        json_schema: dict[str, Any] | None = None,
    ) -> object:
        self.calls.append((system_prompt, user_payload))
        return self.response
