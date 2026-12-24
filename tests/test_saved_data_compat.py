"""Data saved by real users must keep loading after every update.

``tests/data/saved_owner_2026_12.json`` is a frozen copy of the format the
live app wrote in December 2026 (made-up pets and tasks, no real user data).
Never regenerate it to make a failing test pass: if a code change breaks
these tests, the same change would break every existing user's saved
profile on deploy. Make the loader accept the old shape instead.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
import sqlalchemy as sa

from pawpal.domain import Owner
from pawpal.storage import SqlStore

SAVED_2026_12 = Path(__file__).parent / "data" / "saved_owner_2026_12.json"


@pytest.fixture
def saved():
    return json.loads(SAVED_2026_12.read_text(encoding="utf-8"))


@pytest.fixture
def owner(saved):
    return Owner.from_dict(saved)


def _task(owner, task_id):
    return next(t for t in owner.scheduler.tasks if t.taskId == task_id)


def test_owner_and_pets_load(owner):
    assert owner.name == "Avery"
    assert (owner.startTime, owner.endTime) == (dt.time(7), dt.time(19))
    assert [p.name for p in owner.pets] == ["Mochi", "Jack"]
    mochi = owner.pets[0]
    assert (mochi.breed, mochi.medication) == ("Shiba Inu", "Joint supplement")
    assert len(owner.scheduler.tasks) == 5


def test_tasks_stay_linked_to_their_pets(owner):
    assert _task(owner, "t-walk-mochi").pet is owner.pets[0]
    assert _task(owner, "t-walk-jack").pet is owner.pets[1]


def test_do_together_walks_stay_together(owner):
    walks = [_task(owner, "t-walk-mochi"), _task(owner, "t-walk-jack")]
    assert {t.groupId for t in walks} == {"g-walk"}
    assert all(t.preferredTime == dt.time(8) and t.recurrence == "daily" for t in walks)


def test_medication_keeps_its_time_window_and_notes(owner):
    pill = _task(owner, "t-pill")
    assert pill.taskType == "medication"
    assert pill.flexibility == "preferred"
    assert pill.preferredTime == dt.time(12)
    assert pill.notes == "with food"


def test_vet_visit_and_completed_task_keep_their_state(owner):
    vet = _task(owner, "t-vet")
    assert (vet.preferredTime, vet.recurrence) == (dt.time(15, 30), "weekly")
    assert vet.dueDate == dt.date(2026, 12, 24)
    assert _task(owner, "t-feed").completed is True
    assert _task(owner, "t-pill").completed is False


def test_loading_then_saving_changes_nothing(owner, saved):
    assert owner.to_dict() == saved


def test_old_row_loads_through_the_database_store(tmp_path, saved):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'compat.db'}")
    store = SqlStore(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.insert(store.table).values(
                user_id="user-a",
                data=SAVED_2026_12.read_text(encoding="utf-8"),
                updated_at=dt.datetime.now(dt.timezone.utc),
            )
        )
    loaded = store.load("user-a")
    assert loaded is not None
    assert loaded.to_dict() == saved
