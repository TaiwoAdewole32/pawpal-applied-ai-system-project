"""Regression tests for bugs fixed during the December 2026 maintenance pass.

Each test names the bug it pins down so a future reader knows why it exists.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from datetime import date, time, timedelta

import pytest

from pawpal.domain import CorruptDataError, Owner
from pawpal.persistence import atomic_write_json, backup_corrupt_file
from pawpal.retrieval import DEFAULT_RULES_PATH, retrieve_rules
from pawpal.validator import find_conflicts
from pawpal.snapshot import build_schedule_snapshot
from pawpal.sentinel import ApprovalStatus, PawPalSentinel, WorkflowStatus
from support.builders import owner_with_overlap
from support.fakes import QueueAIClient
from support.responses import critic_needs, no_rules, repair_move


# --- Cache key ------------------------------------------------------------


def test_owner_cache_key_is_hashed_by_streamlit():
    """Bug: `_mtime` was underscore-prefixed, which st.cache_data does not hash,
    so the cached Owner never refreshed after data.json changed."""
    import app

    params = inspect.signature(app._load_owner_cached).parameters
    assert all(not name.startswith("_") for name in params)


# --- Persistence ----------------------------------------------------------


def test_corrupt_data_file_raises_instead_of_looking_empty(tmp_path):
    """Bug: bad JSON returned None, the app treated it as "no owner", and the
    next save silently destroyed the user's data."""
    path = tmp_path / "data.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(CorruptDataError):
        Owner.load_from_json(str(path))

    backup = backup_corrupt_file(path)
    assert backup.read_text(encoding="utf-8") == "{not json"


def test_missing_keys_are_reported_as_corrupt(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps({"pets": []}), encoding="utf-8")
    with pytest.raises(CorruptDataError):
        Owner.load_from_json(str(path))


def test_failed_manual_save_leaves_previous_file_intact(tmp_path):
    """Bug: manual saves opened the target with "w" and could truncate it."""
    path = tmp_path / "data.json"
    owner, _, _ = owner_with_overlap()
    owner.save_to_json(str(path))
    before = path.read_text(encoding="utf-8")

    owner.preferences = {"bad": object()}  # not JSON-serializable
    with pytest.raises(TypeError):
        owner.save_to_json(str(path))

    assert path.read_text(encoding="utf-8") == before
    assert list(tmp_path.iterdir()) == [path]  # temp file cleaned up


def test_atomic_write_rejects_nan(tmp_path):
    with pytest.raises(ValueError):
        atomic_write_json(tmp_path / "x.json", {"value": float("nan")})


# --- Retrieval ------------------------------------------------------------


def test_rules_load_regardless_of_working_directory(tmp_path, monkeypatch):
    """Bug: the rules path was validated relative to the module but opened
    relative to the CWD, so launching from elsewhere silently lost all rules."""
    monkeypatch.chdir(tmp_path)
    assert retrieve_rules("medication fixed", DEFAULT_RULES_PATH)


# --- Conflicts across dates -----------------------------------------------


def test_tasks_on_different_days_never_conflict():
    """Bug: overlap checks ignored due dates, so tomorrow's recurring task
    'conflicted' with today's plan and could get a valid move rejected."""
    owner, _, _ = owner_with_overlap(walk_due=date.today() + timedelta(days=1))

    assert owner.scheduler.detectConflicts() == []
    assert owner.scheduler.getConflictWarnings() == []
    assert find_conflicts(build_schedule_snapshot(owner).tasks) == []


def test_same_day_overlap_is_still_detected():
    owner, _, _ = owner_with_overlap()
    assert len(owner.scheduler.detectConflicts()) == 2
    assert len(find_conflicts(build_schedule_snapshot(owner).tasks)) == 1


# --- Sentinel workflow ----------------------------------------------------


def test_validator_crash_fails_closed_and_is_logged():
    """Bug: validate() was the only unguarded stage; an exception skipped
    _finalize_run, so the run was never logged."""

    class ExplodingValidator:
        def validate(self, snapshot, proposed_changes):
            raise RuntimeError("boom")

    class RecordingLogger:
        def __init__(self):
            self.runs = []

        def log_run(self, run, *, prompt_version):
            self.runs.append(run)

    owner, _, walk = owner_with_overlap()
    logger = RecordingLogger()
    client = QueueAIClient(critic_needs(("med-1", "walk-1")), repair_move("09:00"))
    sentinel = PawPalSentinel(
        client, validator=ExplodingValidator(), rule_retriever=no_rules, logger=logger
    )

    run = sentinel.review_plan(owner)

    assert run.status is WorkflowStatus.FAILED
    assert "RuntimeError" in run.message
    assert logger.runs == [run]
    assert walk.preferredTime == time(8)


def test_review_does_not_overwrite_the_generated_plan():
    """Bug: review_plan called generatePlan(), replacing what the Generate
    Schedule page showed."""
    owner, _, _ = owner_with_overlap()
    scheduler = owner.scheduler
    assert scheduler.planGenerated is False

    client = QueueAIClient(critic_needs(("med-1", "walk-1")), repair_move("09:00"))
    PawPalSentinel(client, rule_retriever=no_rules, enable_logging=False).review_plan(owner)

    assert scheduler.planGenerated is False
    assert scheduler.dailyPlan == []
    assert scheduler.unscheduledTasks == []


def test_run_id_survives_replace():
    run = dataclasses.replace(
        PawPalSentinel(QueueAIClient(), enable_logging=False).review_plan("not an owner"),
    )
    assert run.run_id
    assert dataclasses.replace(run, warnings=("x",)).run_id == run.run_id


def test_rejected_run_cannot_be_approved_by_a_new_sentinel(tmp_path):
    """Bug: the app creates a new sentinel per click and the decided-run set
    lived on the instance (keyed by id(run)), so approve-after-reject was not
    blocked across clicks."""
    owner, _, walk = owner_with_overlap()
    closed: set[tuple[str, str]] = set()
    client = QueueAIClient(critic_needs(("med-1", "walk-1")), repair_move("09:00"))
    run = PawPalSentinel(
        client, rule_retriever=no_rules, enable_logging=False, closed_run_keys=closed
    ).review_plan(owner)
    assert run.can_approve

    rejection = PawPalSentinel(
        QueueAIClient(), enable_logging=False, closed_run_keys=closed
    ).reject(run)
    approval = PawPalSentinel(
        QueueAIClient(), enable_logging=False, closed_run_keys=closed
    ).approve(owner, run, data_file=str(tmp_path / "data.json"))

    assert rejection.rejected is True
    assert approval.success is False
    assert approval.status is ApprovalStatus.NOT_APPROVABLE
    assert walk.preferredTime == time(8)
