"""Google Gemini implementation of ``AIClient`` (``google-genai`` SDK)."""

from __future__ import annotations

import os
import re
import time
from typing import Any

from pawpal.ai.base import (
    AIConfigError,
    CallMetadata,
    ThreadLocalLastCall,
    parse_model_json_object,
    safe_request_error,
    select_model_name,
    serialize_prompt_payload,
)

PROVIDER = "gemini"
API_KEY_ENV = "GEMINI_API_KEY"
DEFAULT_MODEL_NAME = "gemini-3.1-flash-lite"
DEFAULT_TIMEOUT_SECONDS = 60.0

# Gemini model IDs use the ``gemini-...`` family. The SDK also accepts a
# leading ``models/`` prefix, which is normalized away so logs and UI messages
# use one consistent form.
MODEL_ID_PATTERN = re.compile(r"^gemini-[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)


class GeminiAIClient(ThreadLocalLastCall):
    """Production ``AIClient`` backed by the Gemini SDK."""

    provider = PROVIDER

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str | None = None,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ):
        api_key = api_key or os.getenv(API_KEY_ENV)
        if not api_key:
            raise AIConfigError(
                f"Missing {API_KEY_ENV} environment variable. "
                "Set it in your shell or .env file to enable AI review features."
            )

        try:
            from google import genai
        except (ImportError, ModuleNotFoundError):
            raise AIConfigError(
                "The google-genai package is not installed. "
                "Run 'uv sync' to enable Gemini review features."
            ) from None

        self._api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.last_call: CallMetadata | None = None
        self.model_name, self.configuration_warning = select_model_name(
            model_name,
            os.getenv("PAWPAL_MODEL_NAME"),
            pattern=MODEL_ID_PATTERN,
            default=DEFAULT_MODEL_NAME,
            provider_label="Gemini",
            strip_prefix="models/",
        )

        try:
            self.client = genai.Client(api_key=api_key)
        except Exception as exc:
            # Do not echo raw SDK setup text because some clients include
            # headers or request details in exception messages.
            raise AIConfigError(
                f"AI client setup failed safely ({type(exc).__name__})."
            ) from None

    def _config(self, system_prompt: str, json_schema: dict[str, Any] | None) -> Any:
        from google.genai import types

        options: dict[str, Any] = {
            # The system prompt travels in the dedicated field instead of being
            # concatenated into user content, so payload data cannot
            # masquerade as instructions.
            "system_instruction": system_prompt.strip(),
            "response_mime_type": "application/json",
            "http_options": types.HttpOptions(
                timeout=int(getattr(self, "timeout_seconds", DEFAULT_TIMEOUT_SECONDS) * 1000)
            ),
        }
        if json_schema is not None:
            options["response_json_schema"] = json_schema
        return types.GenerateContentConfig(**options)

    def generate_json(
        self,
        system_prompt: str,
        user_payload: dict,
        *,
        json_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Call Gemini and return one defensively parsed JSON object."""
        payload_text = serialize_prompt_payload(
            system_prompt, user_payload, secret=self._api_key
        )

        started = time.perf_counter()
        try:
            response = self.client.models.generate_content(
                model=self.model_name,
                contents=payload_text,
                config=self._config(system_prompt, json_schema),
            )
            raw_text = getattr(response, "text", None)
        except Exception as exc:
            # Classification uses only a sanitized copy of the exception text.
            # The literal API key and raw SDK payload never reach Streamlit or logs.
            raise AIConfigError(
                safe_request_error(
                    exc,
                    secret=self._api_key,
                    provider_label="Gemini",
                    key_env_var=API_KEY_ENV,
                    default_model=DEFAULT_MODEL_NAME,
                )
            ) from None

        usage = getattr(response, "usage_metadata", None)
        self.last_call = CallMetadata(
            provider=PROVIDER,
            model=self.model_name,
            latency_ms=round((time.perf_counter() - started) * 1000),
            input_tokens=getattr(usage, "prompt_token_count", None),
            output_tokens=getattr(usage, "candidates_token_count", None),
            request_id=getattr(response, "response_id", None),
        )

        # Keep malformed model output distinct from configuration/network errors
        # so the workflow can classify it as INVALID_AI_OUTPUT.
        return parse_model_json_object(raw_text)
