"""Optional sample pets and tasks for trying PawPal quickly.

Nothing here is applied automatically: the owner chooses "Add sample pets and
tasks" on an empty Pets page. Times are placed relative to the owner's own
availability window, and the medication and walk deliberately overlap so the
AI review has a real conflict to resolve.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from pawpal.domain import Flexibility, Owner, Pet, Priority, Task

# (offset from availability start in minutes, duration, ...) for each sample task.
_SAMPLE_TASKS = (
    # name, type, pet index, offset, minutes, priority, flexibility, recurrence
    ("Breakfast", "feeding", 0, 0, 15, Priority.HIGH, Flexibility.PREFERRED, "daily"),
    ("Morning Medication", "medication", 0, 30, 10, Priority.HIGH, Flexibility.FIXED, "daily"),
    ("Walk", "walk", 0, 30, 30, Priority.MEDIUM, Flexibility.FLEXIBLE, "none"),
    ("Play Time", "play", 1, 120, 20, Priority.LOW, Flexibility.FLEXIBLE, "none"),
)

# The latest sample task ends this many minutes after availability starts.
SAMPLE_SPAN_MINUTES = max(offset + minutes for _, _, _, offset, minutes, *_ in _SAMPLE_TASKS)


def _at_offset(start: time, minutes: int) -> time:
    return (datetime.combine(date.today(), start) + timedelta(minutes=minutes)).time()


def can_add_samples(owner: Owner) -> bool:
    """True when the owner's window is long enough to hold every sample task."""
    return owner.availableMinutes >= SAMPLE_SPAN_MINUTES


def add_sample_pets_and_tasks(owner: Owner) -> None:
    """Add two sample pets and their tasks to ``owner`` (in place).

    Raises ValueError if a sample pet name is already taken or the owner's
    availability window is too short for the sample schedule.
    """
    if not can_add_samples(owner):
        raise ValueError(
            f"Sample tasks need at least {SAMPLE_SPAN_MINUTES} minutes of availability."
        )
    pets = [
        Pet(name="Mochi", species="Dog", breed="Shiba Inu", age=3,
            foodType="Dry kibble", medication="Joint supplement", energyLevel=8),
        Pet(name="Luna", species="Cat", breed="", age=5,
            foodType="Wet food", medication="none", energyLevel=4),
    ]
    taken = {pet.name.casefold() for pet in owner.pets}
    clash = [pet.name for pet in pets if pet.name.casefold() in taken]
    if clash:
        raise ValueError(f"You already have a pet named {', '.join(clash)}.")

    for pet in pets:
        owner.addPet(pet)
    for name, task_type, pet_index, offset, minutes, priority, flexibility, recurrence in _SAMPLE_TASKS:
        owner.scheduler.addTask(
            Task(
                taskName=name,
                taskType=task_type,
                durationMinutes=minutes,
                priority=priority,
                pet=pets[pet_index],
                preferredTime=_at_offset(owner.startTime, offset),
                flexibility=flexibility,
                recurrence=recurrence,
                dueDate=date.today(),
            )
        )
