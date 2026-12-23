"""End-to-end UI flows driven through Streamlit's AppTest.

Each test runs the real app.py in a temporary working directory, so the
developer's data.json is never touched, and injects a scripted AI client, so
no test calls a real provider. The bug-specific tests pin defects found in the
December 2026 stability pass.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from support.fakes import QueueAIClient

APP = str(Path(__file__).resolve().parents[1] / "app.py")


# --- driving helpers -------------------------------------------------------


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A fresh app session in an empty directory with a scripted AI client."""
    monkeypatch.chdir(tmp_path)
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PAWPAL_AI_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["ai_client"] = QueueAIClient()
    at.session_state["ai_status"] = "ready"
    at.session_state["ai_config_warning"] = None
    return at.run()


def widget(seq, label, nth=0):
    return [w for w in seq if getattr(w, "label", None) == label][nth]


def goto(at, section):
    at.sidebar.radio(key="pawpal_active_section").set_value(section).run()


def set_time(at, prefix, hour24, minute=0):
    at.selectbox(key=f"{prefix}_hour").set_value(hour24 % 12 or 12)
    at.selectbox(key=f"{prefix}_minute").set_value(f"{minute:02d}")
    at.selectbox(key=f"{prefix}_ampm").set_value("PM" if hour24 >= 12 else "AM")


def owner_of(at):
    return at.session_state["owner"]


def save_owner(at, name="Avery", start=7, end=19):
    """Fill in the owner form the way a user would (nothing is pre-filled)."""
    widget(at.text_input, "Owner name").input(name)
    set_time(at, "owner_start", start)
    set_time(at, "owner_end", end)
    widget(at.button, "Save Owner").click().run()


def add_pet(at, name):
    widget(at.text_input, "Pet name").input(name)
    widget(at.button, "Add Pet").click().run()


def add_task(at, name, task_type, minutes, hour, *, pet_name=None, flexibility="Flexible"):
    widget(at.text_input, "Task title").input(name)
    widget(at.text_input, "Task type").input(task_type)
    widget(at.number_input, "Duration (minutes)").set_value(minutes)
    widget(at.selectbox, "Flexibility").set_value(flexibility)
    if pet_name is not None:
        pet = next(p for p in owner_of(at).pets if p.name == pet_name)
        widget(at.selectbox, "Pet").set_value(pet.petId)
    set_time(at, "add_task_time", hour)
    widget(at.button, "Add Task").click().run()


def errors(at):
    return [e.value for e in at.error]


def saved_data():
    return json.loads(Path("data.json").read_text(encoding="utf-8"))


def with_owner_and_pets(at, *pets):
    save_owner(at)
    goto(at, "Pets")
    for name in pets:
        add_pet(at, name)
    return at


# --- owner form -------------------------------------------------------------


def test_new_owner_form_starts_blank_and_requires_every_field(app):
    """No preset name or hours: the user must type a name and pick times."""
    assert widget(app.text_input, "Owner name").value == ""
    for part in ("hour", "minute", "ampm"):
        assert app.selectbox(key=f"owner_start_{part}").value is None
        assert app.selectbox(key=f"owner_end_{part}").value is None

    widget(app.text_input, "Owner name").input("Avery")
    widget(app.button, "Save Owner").click().run()
    assert any("Choose the hour, minute and AM/PM" in e for e in errors(app))
    assert "owner" not in app.session_state
    assert not Path("data.json").exists()

    save_owner(app, "Avery", start=8, end=21)
    assert owner_of(app).startTime == dt.time(8, 0)
    assert owner_of(app).endTime == dt.time(21, 0)


def test_existing_owner_sees_their_saved_values(app):
    save_owner(app, "Avery", start=8, end=21)
    fresh = AppTest.from_file(APP, default_timeout=60).run()
    assert widget(fresh.text_input, "Owner name").value == "Avery"
    assert fresh.selectbox(key="owner_start_hour").value == 8
    assert fresh.selectbox(key="owner_end_ampm").value == "PM"


# --- bugs fixed in the stability pass ------------------------------------


def test_owner_can_be_renamed_twice_in_a_row(app):
    """Bug: the name box had no key, so after a rename its changed default
    reset it and the *next* edit was silently discarded."""
    for name in ("First", "Second", "Third"):
        save_owner(app, name)
        assert owner_of(app).name == name
    assert saved_data()["name"] == "Third"


def test_duplicate_pet_names_are_rejected_on_add_and_edit(app):
    """Bug: two pets could share a name, making the pet filter and schedule
    labels ambiguous."""
    with_owner_and_pets(app, "Mochi", "Luna")

    add_pet(app, " mochi ")
    assert any("already have a pet" in e for e in errors(app))
    assert [p.name for p in owner_of(app).pets] == ["Mochi", "Luna"]

    luna = next(p for p in owner_of(app).pets if p.name == "Luna")
    app.text_input(key=f"edit_name_{luna.petId}").input("MOCHI")
    widget(app.button, "Save Changes", nth=1).click().run()
    assert any("already have a pet" in e for e in errors(app))
    assert luna.name == "Luna"


def test_new_task_belongs_to_the_real_pet_and_removing_the_pet_removes_it(app):
    """Bug: the pet dropdown returned a *copy* of the Pet (Streamlit copies
    object widget values), so removing the pet left orphaned tasks in memory
    and on disk."""
    with_owner_and_pets(app, "Mochi", "Luna")
    goto(app, "Schedule a Task")
    add_task(app, "Walk", "walk", 30, 8, pet_name="Mochi")
    mochi = next(p for p in owner_of(app).pets if p.name == "Mochi")
    task = owner_of(app).scheduler.tasks[0]
    assert task.pet is mochi

    goto(app, "Pets")
    app.button(key=f"remove_pet_{mochi.petId}").click().run()

    assert owner_of(app).scheduler.tasks == []
    assert saved_data()["tasks"] == []
    goto(app, "Schedule a Task")
    assert any("No tasks are queued" in i.value for i in app.info)


def test_renaming_a_pet_updates_its_existing_tasks(app):
    with_owner_and_pets(app, "Mochi")
    goto(app, "Schedule a Task")
    add_task(app, "Walk", "walk", 30, 8)
    goto(app, "Pets")
    mochi = owner_of(app).pets[0]
    app.text_input(key=f"edit_name_{mochi.petId}").input("Rex")
    widget(app.button, "Save Changes").click().run()

    goto(app, "Schedule a Task")
    assert owner_of(app).scheduler.tasks[0].pet.name == "Rex"
    widget(app.selectbox, "Pet filter").set_value("Rex").run()
    assert any("· Rex" in m.value for m in app.markdown)


def test_task_running_past_midnight_is_rejected_on_add_and_edit(app):
    """Bug: a 24-hour task at 09:00 was accepted and displayed as
    "9:00 AM–9:00 AM"; tasks must finish the same day."""
    with_owner_and_pets(app, "Mochi")
    goto(app, "Schedule a Task")
    add_task(app, "Marathon", "exercise", 1440, 9)
    assert any("midnight" in e for e in errors(app))
    assert owner_of(app).scheduler.tasks == []

    add_task(app, "Late Play", "play", 60, 22)  # 22:00-23:00 is fine
    task = owner_of(app).scheduler.tasks[0]
    app.number_input(key=f"edit_tdur_queued_{task.taskId}").set_value(180)
    widget(app.button, "Save Changes").click().run()
    assert any("midnight" in e for e in errors(app))
    assert task.durationMinutes == 60


# --- full happy path -------------------------------------------------------


def _critic(task_ids):
    return {
        "status": "needs_revision",
        "summary": "Medication overlaps the walk.",
        "issues": [{
            "issue_type": "schedule_conflict", "task_ids": list(task_ids),
            "severity": "high", "explanation": "Both start at 08:00.", "rule_sections": [],
        }],
        "confidence": 0.9,
    }


def _move(task_id, new_time):
    return {
        "proposed_changes": [{
            "task_id": task_id, "action": "move", "original_time": "08:00",
            "new_time": new_time, "reason": "Move the flexible walk after medication.",
        }],
        "summary": "Move the walk.",
    }


def test_full_flow_ai_review_approve_saves_and_reject_keeps(app):
    with_owner_and_pets(app, "Mochi")
    goto(app, "Schedule a Task")
    add_task(app, "Meds", "medication", 10, 8)
    add_task(app, "Walk", "walk", 30, 8)
    meds, walk = owner_of(app).scheduler.tasks
    assert meds.flexibility.value == "fixed"  # medication is always protected

    goto(app, "Generate Schedule")
    widget(app.button, "Generate Schedule").click().run()
    assert any("overlaps" in e for e in errors(app))
    assert not app.exception

    goto(app, "AI Review")
    client = app.session_state["ai_client"]

    client.responses[:] = [_critic((meds.taskId, walk.taskId)), _move(walk.taskId, "09:30")]
    widget(app.button, "Generate AI Review").click().run()
    widget(app.button, "Reject and Keep Original").click().run()
    assert walk.preferredTime == dt.time(8, 0)

    client.responses[:] = [_critic((meds.taskId, walk.taskId)), _move(walk.taskId, "09:30")]
    widget(app.button, "Generate AI Review").click().run()
    widget(app.button, "Approve Validated Changes").click().run()
    assert walk.preferredTime == dt.time(9, 30)
    saved_walk = next(t for t in saved_data()["tasks"] if t["taskName"] == "Walk")
    assert saved_walk["preferredTime"].startswith("09:30")
    assert not app.exception


def test_unreadable_data_file_is_backed_up_and_app_still_starts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("data.json").write_text("{broken", encoding="utf-8")
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert any("unreadable" in e for e in errors(at))
    assert list(tmp_path.glob("data.json.corrupt-*"))


def test_overlapping_fixed_tasks_explain_why_nothing_moves(app):
    """Two Fixed tasks that clash can't be repaired; say so and say what to do."""
    with_owner_and_pets(app, "Mochi")
    goto(app, "Schedule a Task")
    add_task(app, "Pill A", "Mediciation", 20, 11, flexibility="Fixed")
    add_task(app, "Pill B", "Mediciation", 10, 11, flexibility="Fixed")
    first, second = owner_of(app).scheduler.tasks

    goto(app, "AI Review")
    defer = {
        "proposed_changes": [
            {"task_id": t.taskId, "action": "defer_for_review", "original_time": "11:00",
             "new_time": None, "reason": "Both tasks are fixed."}
            for t in (first, second)
        ],
        "summary": "Defer the fixed-task conflict for review.",
    }
    app.session_state["ai_client"].responses[:] = [_critic((first.taskId, second.taskId)), defer]
    widget(app.button, "Generate AI Review").click().run()

    assert not app.exception
    message = next(w.value for w in app.warning if "all Fixed" in w.value)
    assert "Pill A (Mochi) and Pill B (Mochi)" in message
    assert first.preferredTime == second.preferredTime == dt.time(11)
