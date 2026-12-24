"""Per-user storage (FileStore / SqlStore) and sign-in flows.

SqlStore runs against a real SQLite database file, the same SQLAlchemy code
path as Postgres. App-level tests use AppTest with ``at.user`` to simulate
Google sign-in, so no real identity provider or network is involved.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import sqlalchemy as sa
from streamlit.testing.v1 import AppTest

from pawpal.domain import CorruptDataError, Owner, Pet, Priority, Task
from pawpal.sentinel import ApprovalStatus, PawPalSentinel
from pawpal.storage import FileStore, SqlStore, StorageError
from support.builders import owner_with_overlap
from support.fakes import QueueAIClient
from support.responses import critic_needs, no_rules, repair_move

APP = str(Path(__file__).resolve().parents[1] / "app.py")


@pytest.fixture
def engine(tmp_path):
    eng = sa.create_engine(f"sqlite:///{tmp_path / 'pawpal.db'}")
    yield eng
    eng.dispose()


@pytest.fixture
def store(engine):
    return SqlStore(engine)


def _owner(name="Avery"):
    owner = Owner(name, dt.time(7), dt.time(19), {})
    pet = Pet("Mochi", "Dog", "", 3, "Kibble", "none", 5)
    owner.addPet(pet)
    owner.scheduler.addTask(Task(
        taskName="Walk", taskType="walk", durationMinutes=30, priority=Priority.MEDIUM,
        pet=pet, preferredTime=dt.time(8), dueDate=dt.date.today(),
    ))
    return owner


# --- SqlStore ---------------------------------------------------------------


def test_round_trip_preserves_owner_pets_and_tasks(store):
    store.save("user-a", _owner())
    loaded = store.load("user-a")
    assert loaded.name == "Avery"
    assert [p.name for p in loaded.pets] == ["Mochi"]
    assert loaded.scheduler.tasks[0].pet is loaded.pets[0]


def test_users_never_see_each_others_data(store):
    store.save("user-a", _owner("Avery"))
    store.save("user-b", _owner("Blake"))
    assert store.load("user-a").name == "Avery"
    assert store.load("user-b").name == "Blake"
    assert store.load("user-c") is None


def test_save_updates_existing_row(store, engine):
    store.save("user-a", _owner("Avery"))
    store.save("user-a", _owner("Avery Renamed"))
    assert store.load("user-a").name == "Avery Renamed"
    with engine.connect() as conn:
        assert conn.execute(sa.text(f"select count(*) from {SqlStore.TABLE}")).scalar() == 1


def test_delete_removes_only_that_user(store):
    store.save("user-a", _owner("Avery"))
    store.save("user-b", _owner("Blake"))
    store.delete("user-a")
    assert store.load("user-a") is None
    assert store.load("user-b").name == "Blake"


def test_table_stores_no_name_or_email_columns(engine):
    SqlStore(engine)
    columns = {c["name"] for c in sa.inspect(engine).get_columns(SqlStore.TABLE)}
    assert columns == {"user_id", "data", "updated_at"}


def test_unserializable_owner_leaves_saved_row_untouched(store):
    store.save("user-a", _owner("Avery"))
    broken = _owner("Changed")
    broken.preferences = {"bad": object()}
    with pytest.raises(TypeError):
        store.save("user-a", broken)
    assert store.load("user-a").name == "Avery"


def test_unreadable_row_raises_corrupt_data(store, engine):
    with engine.begin() as conn:
        conn.execute(sa.text(
            f"insert into {SqlStore.TABLE} (user_id, data, updated_at) "
            "values ('user-a', '{broken', CURRENT_TIMESTAMP)"
        ))
    with pytest.raises(CorruptDataError):
        store.load("user-a")


def _write_raw(engine, user_id, raw):
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"insert into {SqlStore.TABLE} (user_id, data, updated_at) "
                "values (:u, :d, CURRENT_TIMESTAMP)"
            ),
            {"u": user_id, "d": raw},
        )


def _backups(engine, user_id):
    with engine.connect() as conn:
        return conn.execute(
            sa.text(f"select data from {SqlStore.BACKUP_TABLE} where user_id = :u"),
            {"u": user_id},
        ).scalars().all()


def test_backup_copies_the_row_once_and_leaves_it_untouched(store, engine):
    _write_raw(engine, "user-a", "{broken")
    assert store.backup("user-a") is True
    assert store.backup("user-a") is True  # a rerun must not pile up copies
    assert _backups(engine, "user-a") == ["{broken"]
    with pytest.raises(CorruptDataError):  # the original is still there
        store.load("user-a")


def test_backup_without_a_row_does_nothing(store, engine):
    assert store.backup("nobody") is False
    assert _backups(engine, "nobody") == []


def test_backup_keeps_a_new_copy_when_the_row_changes(store, engine):
    _write_raw(engine, "user-a", "{broken")
    store.backup("user-a")
    with engine.begin() as conn:
        conn.execute(sa.text(f"update {SqlStore.TABLE} set data = '{{other' where user_id = 'user-a'"))
    store.backup("user-a")
    assert sorted(_backups(engine, "user-a")) == ["{broken", "{other"]


def test_delete_also_removes_backups_for_that_user_only(store, engine):
    _write_raw(engine, "user-a", "{a")
    _write_raw(engine, "user-b", "{b")
    store.backup("user-a")
    store.backup("user-b")
    store.delete("user-a")
    assert _backups(engine, "user-a") == []
    assert _backups(engine, "user-b") == ["{b"]


def test_backup_table_stores_no_name_or_email_columns(engine):
    SqlStore(engine)
    columns = {c["name"] for c in sa.inspect(engine).get_columns(SqlStore.BACKUP_TABLE)}
    assert columns == {"id", "user_id", "data", "backed_up_at"}


def test_database_errors_surface_as_storage_error(store, monkeypatch):
    def fail(*args, **kwargs):
        raise sa.exc.OperationalError("stmt", {}, Exception("db down"))

    monkeypatch.setattr(store.engine, "begin", fail)
    with pytest.raises(StorageError):
        store.save("user-a", _owner())
    with pytest.raises(StorageError):
        store.delete("user-a")
    with pytest.raises(StorageError):
        store.backup("user-a")


@pytest.mark.parametrize("bad_id", ["", "   ", None])
def test_user_id_is_required(store, bad_id):
    with pytest.raises(ValueError):
        store.save(bad_id, _owner())


def test_file_store_round_trip_and_delete(tmp_path):
    files = FileStore(tmp_path / "data.json")
    assert files.load("anyone") is None
    files.save("anyone", _owner())
    assert files.load("anyone").name == "Avery"
    files.delete("anyone")
    assert files.load("anyone") is None


# --- approval through a database store -----------------------------------


def test_failed_database_save_during_approval_rolls_back(store, monkeypatch):
    owner, _, walk = owner_with_overlap()
    store.save("user-a", owner)
    client = QueueAIClient(critic_needs(("med-1", "walk-1")), repair_move("09:00"))
    sentinel = PawPalSentinel(client, rule_retriever=no_rules, enable_logging=False)
    run = sentinel.review_plan(owner)

    def broken_save(user_id, _owner):
        raise StorageError("db down")

    monkeypatch.setattr(store, "save", broken_save)
    result = sentinel.approve(owner, run, save=lambda o: store.save("user-a", o))

    assert result.status is ApprovalStatus.SAVE_FAILED
    assert walk.preferredTime == dt.time(8)


def test_successful_approval_is_saved_to_the_database(store):
    owner, _, walk = owner_with_overlap()
    client = QueueAIClient(critic_needs(("med-1", "walk-1")), repair_move("09:00"))
    sentinel = PawPalSentinel(client, rule_retriever=no_rules, enable_logging=False)
    run = sentinel.review_plan(owner)

    result = sentinel.approve(owner, run, save=lambda o: store.save("user-a", o))

    assert result.success is True
    saved_walk = next(t for t in store.load("user-a").scheduler.tasks if t.taskId == "walk-1")
    assert saved_walk.preferredTime == dt.time(9)


# --- app in database mode (simulated Google sign-in) ------------------------


@pytest.fixture
def db_app(tmp_path, monkeypatch):
    """Factory for app sessions in database mode against one SQLite file."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PAWPAL_STORAGE", "database")
    monkeypatch.setenv("PAWPAL_DATABASE_URL", f"sqlite:///{tmp_path / 'app.db'}")
    for name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PAWPAL_AI_PROVIDER"):
        monkeypatch.delenv(name, raising=False)

    def make(user=None):
        at = AppTest.from_file(APP, default_timeout=60)
        if user is not None:
            at.user = user
        # With no user given, AppTest's default user has no is_logged_in key,
        # exactly like a real server without [auth] configured.
        return at.run()

    return make


def _signed_in(sub, name):
    return {"is_logged_in": True, "sub": sub, "name": name, "email": f"{sub}@example.com"}


def _create_owner(at, name):
    next(w for w in at.text_input if w.label == "Owner name").input(name)
    for prefix, hour in (("owner_start", 7), ("owner_end", 19)):
        at.selectbox(key=f"{prefix}_hour").set_value(hour % 12 or 12)
        at.selectbox(key=f"{prefix}_minute").set_value("00")
        at.selectbox(key=f"{prefix}_ampm").set_value("PM" if hour >= 12 else "AM")
    next(b for b in at.button if b.label == "Save Owner").click().run()


@pytest.mark.parametrize("user", [None, {"is_logged_in": False}], ids=["auth-unconfigured", "signed-out"])
def test_signed_out_visitor_sees_only_the_welcome_screen(db_app, user):
    at = db_app(user)
    assert not at.exception
    assert [b.label for b in at.button] == ["Sign in with Google"]
    assert not any(w.label == "Owner name" for w in at.text_input)
    assert not Path("data.json").exists()


def test_each_account_gets_its_own_saved_data(db_app):
    avery = db_app(_signed_in("google-avery", "Avery"))
    _create_owner(avery, "Avery")
    assert not avery.exception

    blake = db_app(_signed_in("google-blake", "Blake"))
    assert next(w for w in blake.text_input if w.label == "Owner name").value == ""

    avery_returns = db_app(_signed_in("google-avery", "Avery"))
    assert avery_returns.session_state["owner"].name == "Avery"
    assert not Path("data.json").exists()  # nothing written to the local file


def test_unreadable_saved_data_is_kept_safe_and_never_replaced(db_app, tmp_path):
    """A row this version can't read must not be treated as 'no data yet':
    the next save would overwrite the user's real pets and tasks."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    SqlStore(engine)
    _write_raw(engine, "google-avery", '{"name": "Avery", "future_format": true}')

    at = db_app(_signed_in("google-avery", "Avery"))
    assert not at.exception
    assert any("safe and unchanged" in e.value for e in at.error)
    assert "owner" not in at.session_state
    assert not any(w.label == "Owner name" for w in at.text_input)
    sidebar_labels = {b.label for b in at.sidebar.button}
    assert {"Sign out", "Delete my data"} <= sidebar_labels

    at.run()  # reruns must not pile up backup copies
    with engine.connect() as conn:
        row = conn.execute(
            sa.text(f"select data from {SqlStore.TABLE} where user_id = 'google-avery'")
        ).scalar_one()
    assert row == '{"name": "Avery", "future_format": true}'
    assert _backups(engine, "google-avery") == [row]


def test_delete_my_data_needs_confirmation_and_removes_everything(db_app):
    at = db_app(_signed_in("google-avery", "Avery"))
    _create_owner(at, "Avery")
    assert at.sidebar.button(key="delete_my_data").disabled
    at.sidebar.checkbox(key="confirm_delete_my_data").check().run()
    at.sidebar.button(key="delete_my_data").click().run()
    assert not at.exception
    assert "owner" not in at.session_state
    fresh = db_app(_signed_in("google-avery", "Avery"))
    assert "owner" not in fresh.session_state


# --- configuration helpers ----------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (
            "postgresql://u:p%40ss@ep-x.neon.tech/neondb?sslmode=require&channel_binding=require",
            "postgresql+pg8000://u:p%40ss@ep-x.neon.tech/neondb",
        ),
        ("postgres://u:p@host/db", "postgresql+pg8000://u:p@host/db"),
        ("postgresql+pg8000://u:p@host/db", "postgresql+pg8000://u:p@host/db"),
        ("sqlite:///local.db", "sqlite:///local.db"),
    ],
)
def test_pasted_database_urls_are_normalized_for_pg8000(given, expected):
    """Neon's copy-paste URL must work as-is; TLS comes from a verified SSL
    context, so libpq-only options like sslmode are dropped."""
    import app

    assert app._normalize_database_url(given) == expected


def test_database_mode_without_auth_config_explains_and_disables_sign_in(db_app):
    at = db_app()
    assert any("Sign-in isn't set up" in e.value for e in at.error)
    assert at.button[0].label == "Sign in with Google"
    assert at.button[0].disabled
