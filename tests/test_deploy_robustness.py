"""Hardening found in the pre-deployment review.

* The shared AI client keeps ``last_call`` per thread, so concurrent
  visitors' reviews never record each other's call metadata.
* A concurrent first save (two tabs, a double click) retries instead of
  failing with a duplicate-key error, for owners and AI usage counts.
* app.py runs even when the host installs only the dependencies and not
  the pawpal package itself.
"""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
import threading
from pathlib import Path

import sqlalchemy as sa

from pawpal.ai.base import CallMetadata, ThreadLocalLastCall
from pawpal.domain import Owner
from pawpal.storage import SqlStore
from pawpal.usage import SqlUsageCounter

ROOT = Path(__file__).resolve().parents[1]


def test_last_call_is_isolated_per_thread():
    client = ThreadLocalLastCall()
    mine = CallMetadata(provider="gemini", model="m", latency_ms=1)
    client.last_call = mine
    seen_in_other_thread = []

    def other_visitor():
        seen_in_other_thread.append(client.last_call)
        client.last_call = CallMetadata(provider="gemini", model="m", latency_ms=2)

    worker = threading.Thread(target=other_visitor)
    worker.start()
    worker.join()

    assert seen_in_other_thread == [None]
    assert client.last_call is mine  # the other visitor's call didn't overwrite it


def test_real_clients_use_thread_local_last_call():
    from pawpal.ai.anthropic_client import AnthropicAIClient
    from pawpal.ai.gemini import GeminiAIClient

    assert issubclass(GeminiAIClient, ThreadLocalLastCall)
    assert issubclass(AnthropicAIClient, ThreadLocalLastCall)


def _fail_first_begin_with_integrity_error(engine, monkeypatch):
    """Simulate losing a race: the first transaction hits a duplicate key."""
    real_begin = engine.begin
    calls = {"n": 0}

    def begin():
        calls["n"] += 1
        if calls["n"] == 1:
            raise sa.exc.IntegrityError("insert", {}, Exception("duplicate key"))
        return real_begin()

    monkeypatch.setattr(engine, "begin", begin)
    return calls


def test_owner_save_retries_after_a_concurrent_insert(tmp_path, monkeypatch):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'race.db'}")
    store = SqlStore(engine)
    calls = _fail_first_begin_with_integrity_error(engine, monkeypatch)
    store.save("user-a", Owner("Avery", dt.time(7), dt.time(19), {}))
    assert calls["n"] == 2
    assert store.load("user-a").name == "Avery"
    engine.dispose()


def test_usage_record_retries_after_a_concurrent_insert(tmp_path, monkeypatch):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'race.db'}")
    counter = SqlUsageCounter(engine)
    day = dt.date(2026, 12, 24)
    calls = _fail_first_begin_with_integrity_error(engine, monkeypatch)
    counter.record("user-a", day)
    assert calls["n"] == 2
    assert counter.count("user-a", day) == 1
    engine.dispose()


def test_app_falls_back_to_src_when_pawpal_is_not_installed(tmp_path):
    """Run app.py's import block in a fresh interpreter that can't see pawpal."""
    src = ROOT / "src"
    script = (
        "import importlib.util, os, sys\n"
        # Remove the editable install's src entry, as on a deps-only host.
        f"src = os.path.normcase({str(src)!r})\n"
        "sys.path = [p for p in sys.path if os.path.normcase(os.path.abspath(p or '.')) != src]\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "assert importlib.util.find_spec('pawpal') is None, 'pawpal still importable'\n"
        "import app\n"
        "import pawpal\n"
        "print(pawpal.__path__[0])\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, cwd=tmp_path, timeout=120
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert Path(result.stdout.strip().splitlines()[-1]) == src / "pawpal"


# --- code updates without a server restart -----------------------------------


def test_code_version_changes_when_package_source_changes(tmp_path, monkeypatch):
    """Streamlit Cloud pulls new code into the running server. The cached
    store, usage counter and AI client must then be rebuilt from the new
    classes, so their cache key includes a fingerprint of the package."""
    import pawpal

    import app

    package = tmp_path / "pawpal"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    module = package / "usage.py"
    module.write_text("def counts(): ...\n", encoding="utf-8")
    monkeypatch.setattr(pawpal, "__file__", str(package / "__init__.py"))

    before = app._code_version()
    assert app._code_version() == before  # stable between reruns
    module.write_text("def counts(): ...\ndef new_method(): ...\n", encoding="utf-8")
    assert app._code_version() != before


def test_cached_database_objects_are_rebuilt_for_new_code(tmp_path, monkeypatch):
    """Regression: after a deploy, AI Review crashed with AttributeError on
    `counter.counts` because the cached counter was built by the old class."""
    import app

    monkeypatch.setenv("PAWPAL_STORAGE", "database")
    monkeypatch.setenv("PAWPAL_DATABASE_URL", f"sqlite:///{tmp_path / 'app.db'}")

    monkeypatch.setattr(app, "_code_version", lambda: "old-code")
    old_counter, old_store = app._usage_counter(), app._store()
    assert app._usage_counter() is old_counter  # still cached within one version

    monkeypatch.setattr(app, "_code_version", lambda: "new-code")
    assert app._usage_counter() is not old_counter
    assert app._store() is not old_store
