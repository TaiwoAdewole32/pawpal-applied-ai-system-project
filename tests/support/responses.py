"""Canned critic / repair payloads shaped exactly like valid model output."""

from __future__ import annotations

from collections.abc import Iterable


def critic_needs(task_ids: Iterable[str], issue_type: str = "schedule_conflict") -> dict:
    return {
        "status": "needs_revision",
        "summary": "The tasks overlap.",
        "issues": [
            {
                "issue_type": issue_type,
                "task_ids": list(task_ids),
                "severity": "high",
                "explanation": "The supplied deterministic evidence shows an overlap.",
                "rule_sections": [],
            }
        ],
        "confidence": 0.95,
    }


def critic_clear() -> dict:
    return {
        "status": "no_change_needed",
        "summary": "No supported scheduling issue was found.",
        "issues": [],
        "confidence": 0.9,
    }


def repair_move(new_time: str, task_id: str = "walk-1", original_time: str = "08:00") -> dict:
    return {
        "proposed_changes": [
            {
                "task_id": task_id,
                "action": "move",
                "original_time": original_time,
                "new_time": new_time,
                "reason": "Move the flexible walk.",
            }
        ],
        "summary": "Move the walk only.",
    }


def no_rules(query, path, top_k):
    """Rule retriever stub that returns no evidence."""
    return []
