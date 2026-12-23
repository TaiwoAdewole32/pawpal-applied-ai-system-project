"""Medication may be relaxed to "preferred" and then moves at most 60 minutes.

Medication stays Fixed by default and when "flexible" is requested (the task
form's default), so loosening a dose is always a deliberate owner choice.
Appointments never move. The validator, not the AI, enforces the window.
"""

from __future__ import annotations

import datetime as dt

import pytest

from pawpal.agents.repair import REPAIR_AGENT_SYSTEM_PROMPT
from pawpal.domain import (
    MEDICATION_MAX_SHIFT_MINUTES,
    Flexibility,
    Owner,
    Pet,
    Priority,
    Task,
    resolve_flexibility,
)
from pawpal.snapshot import build_schedule_snapshot
from pawpal.validator import ScheduleValidator


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        (None, Flexibility.FIXED),
        ("fixed", Flexibility.FIXED),
        ("flexible", Flexibility.FIXED),  # the form default never relaxes a dose
        ("preferred", Flexibility.PREFERRED),
    ],
)
def test_medication_is_fixed_unless_preferred_is_chosen(requested, expected):
    assert resolve_flexibility("medication", requested) is expected


@pytest.mark.parametrize("requested", ["preferred", "flexible"])
def test_appointments_are_always_fixed(requested):
    assert resolve_flexibility("vet appointment", requested) is Flexibility.FIXED


def _owner_with_med(flexibility: str, task_type: str = "medication") -> Owner:
    owner = Owner("Avery", dt.time(7), dt.time(19), {})
    pet = Pet("Mochi", "Dog", "", 3, "Kibble", "Joint supplement", 5)
    owner.addPet(pet)
    owner.scheduler.addTask(Task(
        taskId="med", taskName="Pill", taskType=task_type, durationMinutes=10,
        priority=Priority.HIGH, pet=pet, preferredTime=dt.time(12),
        flexibility=flexibility, dueDate=dt.date.today(),
    ))
    return owner


def _move_to(owner: Owner, new_time: str):
    change = {"task_id": "med", "action": "move", "original_time": "12:00",
              "new_time": new_time, "reason": "test"}
    return ScheduleValidator().validate(build_schedule_snapshot(owner), [change])


@pytest.mark.parametrize("new_time", ["13:00", "11:00", "12:30"])
def test_preferred_medication_may_move_within_the_window(new_time):
    result = _move_to(_owner_with_med("preferred"), new_time)
    assert result.valid, result.errors
    assert result.checks["medication_tasks_unchanged"] is True


@pytest.mark.parametrize("new_time", ["13:01", "10:59", "15:00"])
def test_preferred_medication_cannot_move_beyond_the_window(new_time):
    result = _move_to(_owner_with_med("preferred"), new_time)
    assert not result.valid
    assert result.checks["medication_tasks_unchanged"] is False
    assert any(f"at most {MEDICATION_MAX_SHIFT_MINUTES} minutes" in e for e in result.errors)


def test_fixed_medication_cannot_move_even_a_minute():
    result = _move_to(_owner_with_med("fixed"), "12:01")
    assert not result.valid
    assert result.checks["fixed_tasks_unchanged"] is False


def test_preferred_medication_moves_within_window_through_approval():
    """End to end: a valid 30-minute move is applied when the owner approves."""
    from pawpal.sentinel import PawPalSentinel
    from support.fakes import QueueAIClient
    from support.responses import critic_needs, no_rules, repair_move

    owner = _owner_with_med("preferred")
    walk = Task(taskId="walk", taskName="Walk", taskType="walk", durationMinutes=30,
                priority=Priority.MEDIUM, pet=owner.pets[0], preferredTime=dt.time(12),
                flexibility="fixed", dueDate=dt.date.today())
    owner.scheduler.addTask(walk)
    client = QueueAIClient(
        critic_needs(("med", "walk")),
        repair_move("12:30", task_id="med", original_time="12:00"),
    )
    sentinel = PawPalSentinel(client, rule_retriever=no_rules, enable_logging=False)
    run = sentinel.review_plan(owner)
    result = sentinel.approve(owner, run, save=lambda _owner: None)

    assert result.success is True
    assert owner.scheduler.tasks[0].preferredTime == dt.time(12, 30)


def test_repair_prompt_states_the_same_window_the_validator_enforces():
    assert f"by at most {MEDICATION_MAX_SHIFT_MINUTES} minutes" in REPAIR_AGENT_SYSTEM_PROMPT
    assert "{MEDICATION_MAX_SHIFT_MINUTES}" not in REPAIR_AGENT_SYSTEM_PROMPT
