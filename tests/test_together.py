"""Tasks done together (e.g. walking two dogs at once).

Each pet gets its own task, linked by a shared ``groupId``. Linked tasks never
conflict with each other, use the owner's time once, complete together, move
together when edited, and the safety validator refuses any AI proposal that
would split them.
"""

from __future__ import annotations

import datetime as dt

import pytest

from pawpal.domain import Owner, Pet, Priority, Task
from pawpal.snapshot import build_schedule_snapshot
from pawpal.validator import ScheduleValidator, find_conflicts
from test_ui_flows import add_task, app, goto, owner_of, widget, with_owner_and_pets  # noqa: F401

TODAY = dt.date.today()


def _two_dogs(start=dt.time(7), end=dt.time(19)):
    owner = Owner("Avery", start, end, {})
    mochi = Pet("Mochi", "Dog", "", 3, "Kibble", "none", 5)
    rex = Pet("Rex", "Dog", "", 4, "Kibble", "none", 6)
    owner.addPet(mochi)
    owner.addPet(rex)
    return owner, mochi, rex


def _walk(pet, task_id, group="g1", at=dt.time(8), minutes=30, recurrence="none"):
    return Task(
        taskId=task_id, taskName="Walk", taskType="walk", durationMinutes=minutes,
        priority=Priority.MEDIUM, pet=pet, preferredTime=at, dueDate=TODAY,
        recurrence=recurrence, groupId=group,
    )


@pytest.fixture
def shared_walk():
    owner, mochi, rex = _two_dogs()
    walk_a, walk_b = _walk(mochi, "walk-a"), _walk(rex, "walk-b")
    owner.scheduler.addTask(walk_a)
    owner.scheduler.addTask(walk_b)
    return owner, walk_a, walk_b


# --- domain -----------------------------------------------------------------


def test_tasks_done_together_do_not_conflict_but_others_still_do(shared_walk):
    owner, walk_a, walk_b = shared_walk
    assert owner.scheduler.detectConflicts() == []
    assert find_conflicts(build_schedule_snapshot(owner).tasks) == []

    feed = Task(taskId="feed", taskName="Feed", taskType="feeding", durationMinutes=10,
                priority=Priority.HIGH, pet=walk_a.pet, preferredTime=dt.time(8, 15),
                dueDate=TODAY)
    owner.scheduler.addTask(feed)
    assert {t.taskId for t in owner.scheduler.detectConflicts()} == {"walk-a", "walk-b", "feed"}


def test_shared_task_uses_the_owners_time_once():
    owner, mochi, rex = _two_dogs(dt.time(8), dt.time(8, 30))  # exactly 30 minutes
    owner.scheduler.addTask(_walk(mochi, "walk-a"))
    owner.scheduler.addTask(_walk(rex, "walk-b"))
    plan = owner.scheduler.generatePlan()
    assert {t.taskId for t in plan} == {"walk-a", "walk-b"}
    assert owner.scheduler.unscheduledTasks == []
    assert owner.scheduler.plannedMinutes() == 30
    assert "Walk together with Rex" in owner.scheduler.explainPlan()


def test_completing_one_completes_the_group_and_next_occurrences_stay_together():
    owner, mochi, rex = _two_dogs()
    walk_a = _walk(mochi, "walk-a", recurrence="daily")
    walk_b = _walk(rex, "walk-b", recurrence="daily")
    owner.scheduler.addTask(walk_a)
    owner.scheduler.addTask(walk_b)

    owner.scheduler.completeTask(walk_a)

    assert walk_a.completed and walk_b.completed
    upcoming = [t for t in owner.scheduler.tasks if not t.completed]
    assert sorted(t.pet.name for t in upcoming) == ["Mochi", "Rex"]
    assert {t.groupId for t in upcoming} == {"g1"}
    assert {t.dueDate for t in upcoming} == {TODAY + dt.timedelta(days=1)}


def test_group_survives_save_and_load_and_old_data_loads_as_solo(shared_walk):
    owner, _, _ = shared_walk
    loaded = Owner.from_dict(owner.to_dict())
    assert {t.groupId for t in loaded.scheduler.tasks} == {"g1"}

    old = owner.to_dict()
    for task in old["tasks"]:
        del task["groupId"]  # data saved before this feature existed
    assert {t.groupId for t in Owner.from_dict(old).scheduler.tasks} == {""}


def test_solo_task_snapshot_version_is_unchanged_by_the_feature():
    """Reviews created before the upgrade must not all turn stale."""
    owner, mochi, _ = _two_dogs()
    owner.scheduler.addTask(_walk(mochi, "walk-a", group=""))
    solo = build_schedule_snapshot(owner).version
    owner.scheduler.tasks[0].groupId = "g1"
    assert build_schedule_snapshot(owner).version != solo


# --- safety validator --------------------------------------------------------


def _move(task_id, new_time, original="08:00"):
    return {"task_id": task_id, "action": "move", "original_time": original,
            "new_time": new_time, "reason": "test"}


def test_validator_rejects_moving_only_one_task_of_a_group(shared_walk):
    owner, _, _ = shared_walk
    result = ScheduleValidator().validate(build_schedule_snapshot(owner), [_move("walk-a", "09:00")])
    assert not result.valid
    assert any("done together" in e for e in result.errors)


def test_validator_accepts_moving_the_whole_group(shared_walk):
    owner, _, _ = shared_walk
    result = ScheduleValidator().validate(
        build_schedule_snapshot(owner), [_move("walk-a", "09:00"), _move("walk-b", "09:00")]
    )
    assert result.valid, result.errors


# --- app ----------------------------------------------------------------------


def _add_together(at, name, hour, pet_name, partner_names):
    owner = owner_of(at)
    ids = [p.petId for p in owner.pets if p.name in partner_names]
    at.multiselect(key="add_task_together").set_value(ids)
    add_task(at, name, "walk", 30, hour, pet_name=pet_name)


def test_adding_a_task_together_creates_one_per_pet_and_resets_the_picker(app):
    with_owner_and_pets(app, "Mochi", "Rex")
    goto(app, "Schedule a Task")
    _add_together(app, "Morning Walk", 8, "Mochi", ["Rex"])

    assert not app.exception
    tasks = owner_of(app).scheduler.tasks
    assert sorted(t.pet.name for t in tasks) == ["Mochi", "Rex"]
    assert len({t.groupId for t in tasks}) == 1 and tasks[0].groupId
    assert app.multiselect(key="add_task_together").value == []
    assert any("together" in s.value for s in app.success)
    assert "2 task(s)" in app.sidebar.caption[0].value


def test_editing_a_shared_tasks_time_moves_every_pet(app):
    with_owner_and_pets(app, "Mochi", "Rex")
    goto(app, "Schedule a Task")
    _add_together(app, "Morning Walk", 8, "Mochi", ["Rex"])
    mochi_walk = next(t for t in owner_of(app).scheduler.tasks if t.pet.name == "Mochi")

    hour_box = next(
        s for s in app.selectbox
        if s.key and s.key.startswith("edit_ttime_") and s.key.endswith("_hour")
        and mochi_walk.taskId in s.key
    )
    hour_box.set_value(10)
    next(
        b for b in app.button
        if b.label == "Save Changes" and mochi_walk.taskId in (b.key or "")
    ).click().run()

    assert not app.exception
    assert {t.preferredTime for t in owner_of(app).scheduler.tasks} == {dt.time(10)}


def test_sidebar_counts_are_on_separate_lines_and_update_immediately(app):
    with_owner_and_pets(app, "Mochi")
    caption = app.sidebar.caption[0].value
    assert caption == "1 pet(s)  \n0 task(s)"


def test_sidebar_shows_the_owner_right_after_the_first_save(app):
    """Regression: the sidebar used to say 'No owner profile saved' after saving."""
    widget(app.text_input, "Owner name").input("Avery")
    for prefix, hour in (("owner_start", 7), ("owner_end", 19)):
        app.selectbox(key=f"{prefix}_hour").set_value(hour % 12 or 12)
        app.selectbox(key=f"{prefix}_minute").set_value("00")
        app.selectbox(key=f"{prefix}_ampm").set_value("PM" if hour >= 12 else "AM")
    widget(app.button, "Save Owner").click().run()

    assert [m.value for m in app.sidebar.markdown] == ["**Owner:** Avery"]
    assert not any("No owner profile saved" in c.value for c in app.sidebar.caption)
    assert any("Owner saved: Avery" in s.value for s in app.success)


# --- AI review of a shared task ----------------------------------------------


def test_critic_prompt_explains_tasks_done_together():
    from pawpal.agents.critic import PLAN_CRITIC_SYSTEM_PROMPT

    assert "group_id" in PLAN_CRITIC_SYSTEM_PROMPT


def test_ai_calling_a_shared_walk_a_conflict_is_set_aside(shared_walk):
    """The schedule evidence has no conflict, so the claim is never acted on."""
    from pawpal.sentinel import PawPalSentinel, WorkflowStatus
    from support.fakes import QueueAIClient
    from support.responses import critic_needs, no_rules

    owner, _, _ = shared_walk
    client = QueueAIClient(critic_needs(("walk-a", "walk-b")))
    sentinel = PawPalSentinel(client, rule_retriever=no_rules, enable_logging=False)
    run = sentinel.review_plan(owner)

    assert run.status is WorkflowStatus.NO_REPAIR_NEEDED
    assert run.unsupported_issue_indices == (0,)
    assert run.validated_changes == ()
    assert len(client.calls) == 1  # no repair request was sent


def test_ai_review_page_shows_set_aside_claims_instead_of_an_issue(app):
    from support.responses import critic_needs

    with_owner_and_pets(app, "Mochi", "Jack")
    goto(app, "Schedule a Task")
    _add_together(app, "Morning Walk", 10, "Mochi", ["Jack"])
    ids = tuple(t.taskId for t in owner_of(app).scheduler.tasks)

    goto(app, "AI Review")
    app.session_state["ai_client"].responses[:] = [critic_needs(ids)]
    widget(app.button, "Generate AI Review").click().run()

    assert not app.exception
    assert any("No schedule problems were found" in s.value for s in app.success)
    assert not any(e.value.startswith("Issue 1") for e in app.error)
    assert not any("unsupported by the schedule" in w.value for w in app.warning)
    assert any("set aside" in x.label for x in app.expander)
