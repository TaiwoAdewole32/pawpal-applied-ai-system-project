"""Daily AI review limits and the privacy notice (Phase 3)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import sqlalchemy as sa
import streamlit as st
from streamlit.testing.v1 import AppTest

from pawpal.usage import (
    MemoryUsageCounter,
    SqlUsageCounter,
    UsageLimits,
    blocked_reason,
    remaining_for_user,
)
from support.fakes import QueueAIClient
from support.responses import critic_clear
from test_ui_flows import add_task, goto, widget, with_owner_and_pets

APP = str(Path(__file__).resolve().parents[1] / "app.py")
DAY = dt.date(2026, 12, 22)


# --- limits -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("user", "day", "expected"),
    [("", "", UsageLimits(None, None)), ("10", " 200 ", UsageLimits(10, 200)), ("0", "", UsageLimits(0, None))],
)
def test_limits_parse_blank_as_unlimited(user, day, expected):
    assert UsageLimits.parse(user, day) == expected


@pytest.mark.parametrize("bad", ["ten", "-1", "1.5", "1e3"])
def test_a_typo_in_a_limit_is_an_error_not_unlimited(bad):
    with pytest.raises(ValueError, match="whole number"):
        UsageLimits.parse(bad, "")


def test_per_user_limit_blocks_only_that_user():
    counter, limits = MemoryUsageCounter(), UsageLimits(per_user=2)
    for _ in range(2):
        counter.record("a", DAY)
    assert "all 2 of today's" in blocked_reason(counter, limits, "a", DAY)
    assert blocked_reason(counter, limits, "b", DAY) is None
    assert blocked_reason(counter, limits, "a", DAY + dt.timedelta(days=1)) is None
    assert remaining_for_user(counter, limits, "b", DAY) == 2


def test_daily_ceiling_blocks_everyone():
    counter, limits = MemoryUsageCounter(), UsageLimits(per_user=5, per_day=3)
    for user in ("a", "b", "c"):
        counter.record(user, DAY)
    assert "everyone" in blocked_reason(counter, limits, "new-user", DAY)


@pytest.fixture
def engine(tmp_path):
    eng = sa.create_engine(f"sqlite:///{tmp_path / 'usage.db'}")
    yield eng
    eng.dispose()


def test_sql_counter_counts_per_user_and_in_total(engine):
    counter = SqlUsageCounter(engine)
    counter.record("a", DAY)
    counter.record("a", DAY)
    counter.record("b", DAY)
    assert counter.count("a", DAY) == 2
    assert counter.count("b", DAY) == 1
    assert counter.count("c", DAY) == 0
    assert counter.total(DAY) == 3
    assert counter.total(DAY - dt.timedelta(days=1)) == 0


def test_sql_counter_prunes_old_rows_and_stores_no_personal_columns(engine):
    counter = SqlUsageCounter(engine)
    counter.record("a", DAY - dt.timedelta(days=30))
    counter.record("a", DAY)
    with engine.connect() as conn:
        days = conn.execute(sa.text(f"select day from {SqlUsageCounter.TABLE}")).scalars().all()
    assert len(days) == 1
    columns = {c["name"] for c in sa.inspect(engine).get_columns(SqlUsageCounter.TABLE)}
    assert columns == {"user_id", "day", "count"}


# --- app ------------------------------------------------------------------------


@pytest.fixture
def limited_app(tmp_path, monkeypatch):
    """File-mode app with a one-review-per-day limit and a scripted AI."""
    monkeypatch.chdir(tmp_path)
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PAWPAL_AI_PROVIDER", "PAWPAL_STORAGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PAWPAL_MAX_REVIEWS_PER_USER_DAY", "1")
    st.cache_resource.clear()  # fresh in-memory usage counts
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["ai_client"] = QueueAIClient()
    at.session_state["ai_status"] = "ready"
    at.session_state["ai_config_warning"] = None
    yield at.run()
    st.cache_resource.clear()


def _ready_for_review(at):
    with_owner_and_pets(at, "Mochi")
    goto(at, "Schedule a Task")
    add_task(at, "Walk", "walk", 30, 8)
    goto(at, "AI Review")


def test_review_limit_disables_the_button_after_the_last_review(limited_app):
    at = limited_app
    _ready_for_review(at)
    assert any("1 of 1 AI reviews left" in c.value for c in at.caption)

    at.session_state["ai_client"].responses[:] = [critic_clear()]
    widget(at.button, "Generate AI Review").click().run()
    assert not at.exception
    assert len(at.session_state["ai_client"].calls) == 1

    at.run()
    assert widget(at.button, "Generate AI Review").disabled
    assert any("used all 1 of today's AI reviews" in i.value for i in at.info)


def test_invalid_limit_turns_ai_review_off(limited_app, monkeypatch):
    monkeypatch.setenv("PAWPAL_MAX_REVIEWS_PER_USER_DAY", "lots")
    at = limited_app
    _ready_for_review(at)
    assert widget(at.button, "Generate AI Review").disabled
    assert any("whole number" in e.value for e in at.error)


def test_no_limits_set_means_no_counter_caption(limited_app, monkeypatch):
    monkeypatch.delenv("PAWPAL_MAX_REVIEWS_PER_USER_DAY")
    at = limited_app
    _ready_for_review(at)
    assert not widget(at.button, "Generate AI Review").disabled
    assert not any("reviews left" in c.value for c in at.caption)


def test_database_mode_limits_each_account_separately(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAWPAL_STORAGE", "database")
    monkeypatch.setenv("PAWPAL_DATABASE_URL", f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setenv("PAWPAL_MAX_REVIEWS_PER_USER_DAY", "1")
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PAWPAL_AI_PROVIDER"):
        monkeypatch.delenv(name, raising=False)

    def session(sub):
        at = AppTest.from_file(APP, default_timeout=60)
        at.user = {"is_logged_in": True, "sub": sub, "name": sub}
        at.session_state["ai_client"] = QueueAIClient(critic_clear())
        at.session_state["ai_status"] = "ready"
        at.session_state["ai_config_warning"] = None
        return at.run()

    avery = session("google-avery")
    _ready_for_review(avery)
    widget(avery.button, "Generate AI Review").click().run()
    assert not avery.exception

    avery_again = session("google-avery")
    goto(avery_again, "AI Review")
    assert widget(avery_again.button, "Generate AI Review").disabled

    blake = session("google-blake")
    _ready_for_review(blake)
    assert not widget(blake.button, "Generate AI Review").disabled


def test_welcome_screen_has_a_privacy_notice(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAWPAL_STORAGE", "database")
    monkeypatch.setenv("PAWPAL_DATABASE_URL", f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.setenv("PAWPAL_AI_PROVIDER", "gemini")
    at = AppTest.from_file(APP, default_timeout=60).run()
    notice = next(e for e in at.expander if e.label == "Privacy")
    text = " ".join(m.value for m in notice.markdown)
    assert "Google Gemini" in text
    assert "email address is not stored" in text
    assert "never sent" in text


def test_sql_counts_reads_user_and_total_in_one_query(engine):
    from sqlalchemy import event

    counter = SqlUsageCounter(engine)
    for user in ("a", "a", "b"):
        counter.record(user, DAY)
    queries = []
    event.listen(engine, "before_cursor_execute", lambda *a: queries.append(1))
    assert counter.counts("a", DAY) == (2, 3)
    assert counter.counts("nobody", DAY) == (0, 3)
    assert counter.counts("a", DAY + dt.timedelta(days=1)) == (0, 0)
    assert len(queries) == 3  # one per call
