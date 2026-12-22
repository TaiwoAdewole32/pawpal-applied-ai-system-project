"""Provider clients (Claude, Gemini), the provider factory, and call recording.

No test here makes a network call: each real SDK client is constructed with a
fake key (construction is offline) and its request method is swapped for a
stub that records arguments and returns or raises a canned value.
"""

from __future__ import annotations

from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from pawpal.ai.anthropic_client import (
    DEFAULT_MODEL_NAME as CLAUDE_DEFAULT,
    SERVER_FALLBACK_BETA,
    AnthropicAIClient,
)
from pawpal.ai.base import AIConfigError, AIResponseParseError, CallMetadata
from pawpal.ai.factory import create_ai_client, resolve_provider
from pawpal.ai.gemini import GeminiAIClient
from pawpal.ai.schemas import CRITIC_SCHEMA
from pawpal.sentinel import PawPalSentinel, WorkflowStatus
from support.fakes import QueueAIClient
from support.responses import critic_clear, no_rules

KEY = "sk-ant-test-secret"
_ENV = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PAWPAL_AI_PROVIDER", "PAWPAL_MODEL_NAME", "PAWPAL_EFFORT")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in _ENV:
        monkeypatch.delenv(var, raising=False)


def _claude_response(text='{"ok": true}', stop_reason="end_turn", model=CLAUDE_DEFAULT):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        stop_reason=stop_reason,
        model=model,
        usage=SimpleNamespace(input_tokens=120, output_tokens=40),
        _request_id="req_123",
    )


class _Recorder:
    def __init__(self, result):
        self.result = result
        self.kwargs: list[dict] = []

    def __call__(self, **kwargs):
        self.kwargs.append(kwargs)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def _claude(result, **client_kwargs):
    client = AnthropicAIClient(api_key=KEY, **client_kwargs)
    recorder = _Recorder(result)
    client.client = SimpleNamespace(
        messages=SimpleNamespace(create=recorder),
        beta=SimpleNamespace(messages=SimpleNamespace(create=recorder)),
    )
    return client, recorder


def _status_error(cls, status):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request)
    return cls(f"boom {KEY}", response=response, body=None)


# --- Claude ---------------------------------------------------------------


def test_claude_sends_schema_system_prompt_and_refusal_fallback():
    client, recorder = _claude(_claude_response())

    assert client.generate_json("Be a critic.", {"a": 1}, json_schema=CRITIC_SCHEMA) == {"ok": True}

    [kwargs] = recorder.kwargs
    assert kwargs["model"] == CLAUDE_DEFAULT
    assert kwargs["system"] == "Be a critic."
    assert kwargs["messages"] == [{"role": "user", "content": '{"a":1}'}]
    assert kwargs["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": CRITIC_SCHEMA},
    }
    assert kwargs["betas"] == [SERVER_FALLBACK_BETA]
    assert kwargs["fallbacks"] == "default"


def test_claude_records_call_metadata_without_prompt_text():
    client, _ = _claude(_claude_response(model="claude-opus-4-8"))
    client.generate_json("system", {"a": 1})

    meta = client.last_call
    assert meta == CallMetadata(
        provider="anthropic",
        model="claude-opus-4-8",  # the model that actually answered (after a fallback)
        latency_ms=meta.latency_ms,
        input_tokens=120,
        output_tokens=40,
        request_id="req_123",
        stop_reason="end_turn",
    )


def test_claude_model_without_server_fallback_uses_plain_endpoint():
    client, recorder = _claude(_claude_response(), model_name="claude-haiku-5-5")
    client.generate_json("system", {"a": 1})
    assert "fallbacks" not in recorder.kwargs[0]
    assert "betas" not in recorder.kwargs[0]


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_claude_refusal_or_truncation_is_a_controlled_parse_error(stop_reason):
    client, _ = _claude(_claude_response(text='{"ok": tr', stop_reason=stop_reason))
    with pytest.raises(AIResponseParseError, match=stop_reason):
        client.generate_json("system", {"a": 1})


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_status_error(anthropic.AuthenticationError, 401), "not authorized"),
        (_status_error(anthropic.NotFoundError, 404), "was not found"),
        (_status_error(anthropic.RateLimitError, 429), "rate limit"),
        (_status_error(anthropic.InternalServerError, 529), r"temporary error \(529\)"),
        (anthropic.APITimeoutError(request=httpx2.Request("POST", "https://x")), "timed out"),
        (anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x")), "could not be reached"),
    ],
)
def test_claude_sdk_errors_become_safe_config_errors(error, expected):
    client, _ = _claude(error)
    with pytest.raises(AIConfigError, match=expected) as info:
        client.generate_json("system", {"a": 1})
    assert KEY not in str(info.value)


def test_claude_refuses_to_send_its_key_in_a_prompt():
    client, recorder = _claude(_claude_response())
    with pytest.raises(ValueError, match="API key"):
        client.generate_json("system", {"note": KEY})
    assert recorder.kwargs == []


def test_claude_missing_key_is_a_config_error():
    with pytest.raises(AIConfigError, match="ANTHROPIC_API_KEY"):
        AnthropicAIClient()


def test_claude_invalid_env_model_falls_back_with_warning(monkeypatch):
    monkeypatch.setenv("PAWPAL_MODEL_NAME", "gpt-4o")
    client = AnthropicAIClient(api_key=KEY)
    assert client.model_name == CLAUDE_DEFAULT
    assert "not a valid Claude model ID" in client.configuration_warning


@pytest.mark.parametrize(("value", "expected"), [("HIGH", "high"), ("default", None), ("", "medium")])
def test_claude_effort_setting(monkeypatch, value, expected):
    monkeypatch.setenv("PAWPAL_EFFORT", value)
    assert AnthropicAIClient(api_key=KEY).effort == expected


def test_claude_rejects_unknown_effort(monkeypatch):
    monkeypatch.setenv("PAWPAL_EFFORT", "turbo")
    with pytest.raises(AIConfigError, match="PAWPAL_EFFORT"):
        AnthropicAIClient(api_key=KEY)


# --- Gemini ---------------------------------------------------------------


def test_gemini_uses_system_instruction_json_mode_and_schema():
    client = GeminiAIClient.__new__(GeminiAIClient)
    client._api_key, client.model_name, client.timeout_seconds = "g-key", "gemini-test", 30.0
    recorder = _Recorder(SimpleNamespace(text='{"ok": true}', usage_metadata=None, response_id="r1"))
    client.client = SimpleNamespace(models=SimpleNamespace(generate_content=recorder))

    assert client.generate_json("Be a critic.", {"a": 1}, json_schema=CRITIC_SCHEMA) == {"ok": True}

    [kwargs] = recorder.kwargs
    config = kwargs["config"]
    assert kwargs["contents"] == '{"a":1}'  # the system prompt is no longer pasted into contents
    assert config.system_instruction == "Be a critic."
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == CRITIC_SCHEMA
    assert config.http_options.timeout == 30_000
    assert client.last_call.provider == "gemini"


# --- Factory --------------------------------------------------------------


def test_factory_prefers_explicit_provider(monkeypatch):
    monkeypatch.setenv("PAWPAL_AI_PROVIDER", "Gemini")
    assert resolve_provider() == "gemini"
    assert resolve_provider("anthropic") == "anthropic"


@pytest.mark.parametrize(
    ("keys", "expected"),
    [({"ANTHROPIC_API_KEY": "a"}, "anthropic"), ({"GEMINI_API_KEY": "g"}, "gemini"),
     ({"ANTHROPIC_API_KEY": "a", "GEMINI_API_KEY": "g"}, "anthropic")],
)
def test_factory_infers_provider_from_available_key(monkeypatch, keys, expected):
    for name, value in keys.items():
        monkeypatch.setenv(name, value)
    assert resolve_provider() == expected


def test_factory_without_configuration_names_both_keys():
    with pytest.raises(AIConfigError, match="ANTHROPIC_API_KEY or GEMINI_API_KEY"):
        create_ai_client()


def test_factory_rejects_unknown_provider():
    with pytest.raises(AIConfigError, match="must be one of"):
        resolve_provider("openai")


def test_factory_builds_claude_client(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    client = create_ai_client()
    assert isinstance(client, AnthropicAIClient)
    assert client.provider == "anthropic"


# --- Sentinel call recording ----------------------------------------------


def test_sentinel_records_each_ai_call_on_the_run():
    from datetime import date, time

    from pawpal.domain import Owner, Pet, Priority, Task

    meta = CallMetadata(provider="anthropic", model="claude-opus-5-5", latency_ms=5)

    class MeteredClient(QueueAIClient):
        def generate_json(self, *args, **kwargs):
            self.last_call = meta
            return super().generate_json(*args, **kwargs)

    owner = Owner("Jordan", time(7), time(19), {})
    dog = Pet("Mochi", "Dog", "", 2, "Kibble", "none", 5)
    owner.addPet(dog)
    owner.scheduler.addTask(Task(
        taskId="walk-1", taskName="Walk", taskType="walk", durationMinutes=30,
        priority=Priority.MEDIUM, pet=dog, preferredTime=time(9), dueDate=date.today(),
    ))

    run = PawPalSentinel(
        MeteredClient(critic_clear()), rule_retriever=no_rules, enable_logging=False
    ).review_plan(owner)

    assert run.status is WorkflowStatus.NO_REPAIR_NEEDED
    assert run.ai_calls == (meta,)
