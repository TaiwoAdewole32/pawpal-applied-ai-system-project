"""Anthropic Claude implementation of ``AIClient`` (official ``anthropic`` SDK).

Uses the Messages API with native structured outputs
(``output_config.format = json_schema``), so Claude's reply is constrained to
the critic/repair schema before PawPal's own strict parsing runs.

Reliability defaults:

* the SDK retries 408/409/429/5xx and connection errors with exponential
  backoff (``max_retries``), and every request has a timeout;
* ``stop_reason`` is checked before content is read: a refusal or a
  ``max_tokens`` truncation becomes a controlled parse error, never a crash or
  a half-parsed proposal;
* on models that support it, server-side refusal fallback is enabled so a
  policy decline is retried on a fallback model inside the same call.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any

from pawpal.ai.base import (
    AIConfigError,
    AIResponseParseError,
    CallMetadata,
    ThreadLocalLastCall,
    parse_model_json_object,
    safe_request_error,
    select_model_name,
    serialize_prompt_payload,
)

PROVIDER = "anthropic"
API_KEY_ENV = "ANTHROPIC_API_KEY"
DEFAULT_MODEL_NAME = "claude-opus-5-5"
DEFAULT_EFFORT = "medium"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_RETRIES = 2
# Critic/repair replies are small JSON objects; this leaves ample headroom for
# adaptive thinking without risking an SDK HTTP timeout on a non-streaming call.
MAX_OUTPUT_TOKENS = 16_000

MODEL_ID_PATTERN = re.compile(r"^claude-[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)
EFFORT_LEVELS = frozenset({"low", "medium", "high", "xhigh", "max"})

# Models that accept server-side refusal fallback (``fallbacks="default"``).
SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"
SERVER_FALLBACK_MODELS = frozenset(
    {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
)


def _select_effort(value: object) -> str | None:
    """Return a valid effort level, or None to use the model's default."""
    if not isinstance(value, str) or not value.strip():
        return DEFAULT_EFFORT
    normalized = value.strip().lower()
    if normalized == "default":
        return None
    if normalized not in EFFORT_LEVELS:
        raise AIConfigError(
            f"PAWPAL_EFFORT must be one of {', '.join(sorted(EFFORT_LEVELS))} or 'default'."
        )
    return normalized


class AnthropicAIClient(ThreadLocalLastCall):
    """Production ``AIClient`` backed by the Anthropic Messages API."""

    provider = PROVIDER

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str | None = None,
        *,
        effort: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ):
        api_key = api_key or os.getenv(API_KEY_ENV)
        if not api_key:
            raise AIConfigError(
                f"Missing {API_KEY_ENV} environment variable. "
                "Set it in your shell or .env file to enable AI review features."
            )

        try:
            import anthropic
        except (ImportError, ModuleNotFoundError):
            raise AIConfigError(
                "The anthropic package is not installed. "
                "Run 'uv sync' to enable Claude review features."
            ) from None

        self._anthropic = anthropic
        self._api_key = api_key
        self.last_call: CallMetadata | None = None
        self.model_name, self.configuration_warning = select_model_name(
            model_name,
            os.getenv("PAWPAL_MODEL_NAME"),
            pattern=MODEL_ID_PATTERN,
            default=DEFAULT_MODEL_NAME,
            provider_label="Claude",
        )
        self.effort = _select_effort(effort if effort is not None else os.getenv("PAWPAL_EFFORT"))

        try:
            self.client = anthropic.Anthropic(
                api_key=api_key,
                timeout=timeout_seconds,
                max_retries=max_retries,
            )
        except Exception as exc:
            raise AIConfigError(
                f"AI client setup failed safely ({type(exc).__name__})."
            ) from None

    def _request_kwargs(
        self,
        system_prompt: str,
        payload_text: str,
        json_schema: dict[str, Any] | None,
    ) -> tuple[Any, dict[str, Any]]:
        """Return (create function, kwargs) for one Messages API call."""
        output_config: dict[str, Any] = {}
        if self.effort is not None:
            output_config["effort"] = self.effort
        if json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}

        kwargs: dict[str, Any] = {
            "model": self.model_name,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": system_prompt.strip(),
            "messages": [{"role": "user", "content": payload_text}],
        }
        if output_config:
            kwargs["output_config"] = output_config

        if self.model_name in SERVER_FALLBACK_MODELS:
            kwargs["betas"] = [SERVER_FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
            return self.client.beta.messages.create, kwargs
        return self.client.messages.create, kwargs

    def _error_message(self, exc: Exception) -> str:
        """Map typed SDK errors to short, credential-free user messages."""
        sdk = self._anthropic
        if isinstance(exc, (sdk.AuthenticationError, sdk.PermissionDeniedError)):
            return (
                "The AI request was not authorized. "
                f"Verify {API_KEY_ENV} and Claude model access."
            )
        if isinstance(exc, sdk.NotFoundError):
            return (
                f"The configured Claude model '{self.model_name}' was not found. "
                f"Set PAWPAL_MODEL_NAME to a model ID such as '{DEFAULT_MODEL_NAME}', "
                "or leave it blank to use the default."
            )
        if isinstance(exc, sdk.RateLimitError):
            return "The AI service rate limit was reached. Try again later."
        # APITimeoutError subclasses APIConnectionError, so check it first.
        if isinstance(exc, sdk.APITimeoutError):
            return "The AI request timed out. Try the review again in a moment."
        if isinstance(exc, sdk.APIConnectionError):
            return "The AI service could not be reached. Check the connection and try again."
        if isinstance(exc, sdk.APIStatusError):
            if exc.status_code >= 500:
                return (
                    f"The AI service had a temporary error ({exc.status_code}). "
                    "Try again later."
                )
            return f"The AI request was rejected ({exc.status_code})."
        return safe_request_error(
            exc,
            secret=self._api_key,
            provider_label="Claude",
            key_env_var=API_KEY_ENV,
            default_model=DEFAULT_MODEL_NAME,
        )

    def generate_json(
        self,
        system_prompt: str,
        user_payload: dict,
        *,
        json_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Call Claude and return one defensively parsed JSON object."""
        payload_text = serialize_prompt_payload(
            system_prompt, user_payload, secret=self._api_key
        )
        create, kwargs = self._request_kwargs(system_prompt, payload_text, json_schema)

        started = time.perf_counter()
        try:
            response = create(**kwargs)
        except Exception as exc:
            raise AIConfigError(self._error_message(exc)) from None

        usage = getattr(response, "usage", None)
        stop_reason = getattr(response, "stop_reason", None)
        self.last_call = CallMetadata(
            provider=PROVIDER,
            # The served model can differ from the requested one after a
            # server-side refusal fallback; record what actually answered.
            model=getattr(response, "model", None) or self.model_name,
            latency_ms=round((time.perf_counter() - started) * 1000),
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            request_id=getattr(response, "_request_id", None),
            stop_reason=stop_reason,
        )

        # Check why generation stopped before trusting any content.
        if stop_reason == "refusal":
            raise AIResponseParseError("The model declined to produce a review (refusal).")
        if stop_reason == "max_tokens":
            raise AIResponseParseError("The model response was truncated (max_tokens).")

        text = "".join(
            getattr(block, "text", "")
            for block in getattr(response, "content", None) or ()
            if getattr(block, "type", None) == "text"
        )
        return parse_model_json_object(text)
