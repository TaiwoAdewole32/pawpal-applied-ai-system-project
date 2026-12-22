"""Small domain builders shared by several test modules."""

from __future__ import annotations

from datetime import date, time

from pawpal.domain import Owner, Pet, Priority, Task


def owner_with_overlap(
    *, walk_time: time = time(8), walk_due: date | None = None
) -> tuple[Owner, Task, Task]:
    """Owner with a fixed 08:00 medication and a flexible 30-minute walk.

    With the default ``walk_time`` the two overlap; pass ``time(9)`` for a
    conflict-free day. Returns ``(owner, medication, walk)``.
    """
    owner = Owner("Jordan", time(7), time(19), {})
    dog = Pet("Mochi", "Dog", "", 2, "Kibble", "none", 5)
    owner.addPet(dog)
    medication = Task(
        taskId="med-1", taskName="Medication", taskType="medication",
        durationMinutes=30, priority=Priority.HIGH, pet=dog,
        preferredTime=time(8), dueDate=date.today(),
    )
    walk = Task(
        taskId="walk-1", taskName="Walk", taskType="walk",
        durationMinutes=30, priority=Priority.MEDIUM, pet=dog,
        preferredTime=walk_time, dueDate=walk_due or date.today(),
    )
    owner.scheduler.addTask(medication)
    owner.scheduler.addTask(walk)
    return owner, medication, walk
