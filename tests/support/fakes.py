"""The single scripted fake AI client used across the suite."""

from __future__ import annotations

from typing import Any


class QueueAIClient:
    """Fake ``AIClient`` that replays a scripted queue of responses.

    * Accepts responses as one list (``QueueAIClient([a, b])``) or as varargs
      (``QueueAIClient(a, b)``).
    * A queued ``BaseException`` instance is raised instead of returned.
    * Every call is recorded in ``calls`` as ``(system_prompt, user_payload)``;
      the optional structured-output schema is recorded in ``schemas``.
    * An unexpected extra call fails the test loudly.
    """

    def __init__(self, *responses: Any) -> None:
        if len(responses) == 1 and isinstance(responses[0], list):
            responses = tuple(responses[0])
        self.responses: list[Any] = list(responses)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.schemas: list[dict[str, Any] | None] = []

    def generate_json(
        self,
        system_prompt: str,
        user_payload: dict[str, Any],
        *,
        json_schema: dict[str, Any] | None = None,
    ) -> Any:
        self.calls.append((system_prompt, user_payload))
        self.schemas.append(json_schema)
        if not self.responses:
            raise AssertionError("The workflow made an unexpected extra AI call.")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response
