"""JSON Schemas sent to providers for native structured output.

These schemas are the *first* gate: they make the provider emit the right
shape (exact keys, allowed enum values, correct types). They are deliberately
not the only gate. Every response is still strictly re-parsed by
``parse_model_json_object`` and validated by ``CriticResult.from_dict`` /
``RepairResult.from_dict``, and repair proposals still pass the deterministic
``ScheduleValidator``.

The schemas use only the widely supported JSON Schema subset (types, enums,
``required``, ``additionalProperties: false``). Length, count and
known-task-ID limits stay in the local validators. Enum values and field sets
are derived from ``pawpal.snapshot`` so the two layers cannot drift apart.
"""

from __future__ import annotations

from typing import Any

from pawpal.snapshot import (
    _CRITIC_ISSUE_FIELDS,
    _CRITIC_TOP_LEVEL_FIELDS,
    _REPAIR_CHANGE_FIELDS,
    _REPAIR_TOP_LEVEL_FIELDS,
    ALLOWED_REPAIR_ACTIONS,
    CriticStatus,
    IssueSeverity,
    IssueType,
)



def _object(properties: dict[str, Any], fields: frozenset[str]) -> dict[str, Any]:
    if set(properties) != set(fields):
        raise RuntimeError("Structured-output schema drifted from the snapshot field set.")
    return {
        "type": "object",
        "properties": properties,
        "required": sorted(fields),
        "additionalProperties": False,
    }


_STRING_LIST = {"type": "array", "items": {"type": "string"}}
_NULLABLE_TIME = {"type": ["string", "null"]}

CRITIC_SCHEMA: dict[str, Any] = _object(
    {
        "status": {"type": "string", "enum": [s.value for s in CriticStatus]},
        "summary": {"type": "string"},
        "issues": {
            "type": "array",
            "items": _object(
                {
                    "issue_type": {"type": "string", "enum": [t.value for t in IssueType]},
                    "task_ids": _STRING_LIST,
                    "severity": {"type": "string", "enum": [s.value for s in IssueSeverity]},
                    "explanation": {"type": "string"},
                    "rule_sections": _STRING_LIST,
                },
                _CRITIC_ISSUE_FIELDS,
            ),
        },
        "confidence": {"type": "number"},
    },
    _CRITIC_TOP_LEVEL_FIELDS,
)

REPAIR_SCHEMA: dict[str, Any] = _object(
    {
        "proposed_changes": {
            "type": "array",
            "items": _object(
                {
                    "task_id": {"type": "string"},
                    "action": {"type": "string", "enum": list(ALLOWED_REPAIR_ACTIONS)},
                    "original_time": _NULLABLE_TIME,
                    "new_time": _NULLABLE_TIME,
                    "reason": {"type": "string"},
                },
                _REPAIR_CHANGE_FIELDS,
            ),
        },
        "summary": {"type": "string"},
    },
    _REPAIR_TOP_LEVEL_FIELDS,
)
