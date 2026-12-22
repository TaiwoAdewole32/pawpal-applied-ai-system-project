"""Choose and build the configured AI provider client.

``PAWPAL_AI_PROVIDER`` selects the provider (``anthropic`` or ``gemini``).
When it is unset, the first provider whose API key is present wins, with
Anthropic preferred. Everything downstream depends only on the ``AIClient``
protocol, so the safety pipeline is identical whichever provider answers.
"""

from __future__ import annotations

import os

from pawpal.ai.base import AIClient, AIConfigError

PROVIDER_ENV = "PAWPAL_AI_PROVIDER"
PROVIDERS = ("anthropic", "gemini")
_KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}


def resolve_provider(provider: str | None = None) -> str:
    """Return the provider name to use, validating explicit choices."""
    chosen = provider if provider is not None else os.getenv(PROVIDER_ENV, "")
    chosen = chosen.strip().lower()
    if chosen:
        if chosen not in PROVIDERS:
            raise AIConfigError(
                f"{PROVIDER_ENV} must be one of: {', '.join(PROVIDERS)} (got '{chosen}')."
            )
        return chosen
    for name in PROVIDERS:
        if os.getenv(_KEY_ENV[name]):
            return name
    raise AIConfigError(
        "No AI provider is configured. Set ANTHROPIC_API_KEY or GEMINI_API_KEY "
        f"(and optionally {PROVIDER_ENV}) in your shell or .env file to enable AI review."
    )


def create_ai_client(provider: str | None = None) -> AIClient:
    """Build the client for ``provider`` (or the environment's choice)."""
    name = resolve_provider(provider)
    if name == "anthropic":
        from pawpal.ai.anthropic_client import AnthropicAIClient

        return AnthropicAIClient()
    from pawpal.ai.gemini import GeminiAIClient

    return GeminiAIClient()
