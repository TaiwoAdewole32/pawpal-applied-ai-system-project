"""Shared plumbing for the AI agents (critic and repair).

Both agents send project-controlled care rules to the model and run every model
call through the same boundary: call the client, convert transport and parse
failures into the agent's own controlled error, then strictly parse the JSON
and validate it into a typed result. Keeping that boundary in one place means a
safety fix applies to every agent at once.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar

from pawpal.ai.base import AIConfigError, AIResponseParseError, parse_model_json_object
from pawpal.snapshot import AIResponseValidationError

MAX_RULE_CONTENT_CHARS = 1_000
MAX_RETRIEVED_RULES = 3

T = TypeVar("T")


def require_ai_client(ai_client: object) -> None:
    """Reject anything that is not usable as an ``AIClient``."""
    if ai_client is None or not callable(getattr(ai_client, "generate_json", None)):
        raise TypeError("ai_client must provide generate_json(system_prompt, user_payload).")


def normalize_rules(
    retrieved_rules: object,
    error_cls: type[Exception],
) -> list[dict[str, object]]:
    """Validate, de-duplicate and truncate retrieved care rules for a prompt.

    Accepts ``RetrievedRule`` objects or plain mappings. Raises ``error_cls``
    for malformed input rather than sending unvalidated data to a model.
    """
    if retrieved_rules is None:
        return []
    if not isinstance(retrieved_rules, Sequence) or isinstance(
        retrieved_rules, (str, bytes)
    ):
        raise error_cls("retrieved_rules must be a sequence.")

    if len(retrieved_rules) > MAX_RETRIEVED_RULES:
        raise error_cls(
            f"retrieved_rules may contain at most {MAX_RETRIEVED_RULES} sections."
        )

    normalized: list[dict[str, object]] = []
    seen_sections: set[str] = set()
    for index, rule in enumerate(retrieved_rules):
        if isinstance(rule, Mapping):
            section = rule.get("section")
            content = rule.get("content")
            score = rule.get("score", 0.0)
        else:
            section = getattr(rule, "section", None)
            content = getattr(rule, "content", None)
            score = getattr(rule, "score", 0.0)

        if not isinstance(section, str) or not section.strip():
            raise error_cls(f"retrieved_rules[{index}].section must be a non-empty string.")
        if not isinstance(content, str) or not content.strip():
            raise error_cls(f"retrieved_rules[{index}].content must be a non-empty string.")
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(float(score))
            or float(score) < 0
        ):
            raise error_cls(
                f"retrieved_rules[{index}].score must be a finite non-negative number."
            )

        section = section.strip()
        if section in seen_sections:
            continue
        seen_sections.add(section)
        normalized.append(
            {
                "section": section,
                "content": content.strip()[:MAX_RULE_CONTENT_CHARS],
                "score": float(score),
            }
        )
    return normalized


def call_model(
    ai_client: Any,
    system_prompt: str,
    user_payload: dict[str, Any],
    *,
    parse: Callable[[dict[str, Any]], T],
    error_cls: type[Exception],
    agent_name: str,
    output_name: str,
    json_schema: dict[str, Any] | None = None,
) -> T:
    """Call the model and return ``parse(response)`` or raise ``error_cls``.

    * ``AIConfigError`` propagates unchanged: it is a safe, user-facing setup
      message, not a model failure.
    * Any other client failure becomes ``error_cls`` without the raw exception
      text, which can contain request details from a third-party SDK.
    * The response is strictly re-parsed and validated even when the provider
      enforced ``json_schema``: provider-side structured output is a first
      gate, never a substitute for local validation.
    """
    try:
        if json_schema is None:
            raw_response = ai_client.generate_json(system_prompt, user_payload)
        else:
            raw_response = ai_client.generate_json(
                system_prompt, user_payload, json_schema=json_schema
            )
    except AIConfigError:
        raise
    except AIResponseParseError as exc:
        raise error_cls(f"Invalid {output_name} output: {exc}") from None
    except Exception as exc:
        raise error_cls(f"{agent_name} request failed ({type(exc).__name__}).") from None

    try:
        return parse(parse_model_json_object(raw_response))
    except (AIResponseParseError, AIResponseValidationError) as exc:
        raise error_cls(f"Invalid {output_name} output: {exc}") from None
