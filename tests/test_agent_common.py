"""Shared agent plumbing (``pawpal.agents.common``) and the agents' use of it.

The helpers are unit-tested once here. A small set of tests parametrized over
both agents then proves the critic and repair agent are each wired to them
with their own error class and their own structured-output schema. This
replaces eight near-identical critic/repair tests.
"""

from __future__ import annotations

import pytest

from pawpal.agents.common import MAX_RETRIEVED_RULES, call_model, normalize_rules
from pawpal.agents.critic import PlanCritic, PlanCriticError, PlanCriticInputError
from pawpal.agents.repair import RepairAgent, RepairAgentError, RepairAgentInputError
from pawpal.ai.base import AIConfigError
from pawpal.ai.schemas import CRITIC_SCHEMA, REPAIR_SCHEMA
from support.fakes import QueueAIClient


class InputError(Exception):
    pass


# --- normalize_rules ------------------------------------------------------


@pytest.mark.parametrize("bad_score", [True, float("nan"), float("inf"), -1, "high"])
def test_rule_score_must_be_finite_and_non_negative(bad_score):
    with pytest.raises(InputError, match="finite non-negative"):
        normalize_rules([{"section": "General", "content": "Rule", "score": bad_score}], InputError)


def test_more_than_the_rule_limit_is_rejected():
    rules = [{"section": f"Rule {i}", "content": "c", "score": 1.0} for i in range(MAX_RETRIEVED_RULES + 1)]
    with pytest.raises(InputError, match=f"at most {MAX_RETRIEVED_RULES}"):
        normalize_rules(rules, InputError)


@pytest.mark.parametrize("bad_rules", ["a string", 42, {"section": "x"}])
def test_rules_must_be_a_sequence(bad_rules):
    with pytest.raises(InputError, match="sequence"):
        normalize_rules(bad_rules, InputError)


def test_rules_are_deduplicated_stripped_and_truncated():
    rules = [
        {"section": " Meds ", "content": "x" * 5_000, "score": 2},
        {"section": "Meds", "content": "duplicate", "score": 1},
    ]
    [normalized] = normalize_rules(rules, InputError)
    assert normalized["section"] == "Meds"
    assert len(normalized["content"]) == 1_000
    assert normalized["score"] == 2.0


# --- call_model -----------------------------------------------------------


def _call(client, schema=None):
    return call_model(
        client, "system", {"x": 1},
        parse=lambda data: data,
        error_cls=InputError, agent_name="Test agent", output_name="test",
        json_schema=schema,
    )


def test_client_failure_becomes_controlled_error_without_raw_text():
    with pytest.raises(InputError, match=r"Test agent request failed \(RuntimeError\)") as info:
        _call(QueueAIClient(RuntimeError("raw provider details")))
    assert "raw provider details" not in str(info.value)


def test_configuration_error_propagates_unchanged():
    with pytest.raises(AIConfigError, match="unavailable"):
        _call(QueueAIClient(AIConfigError("AI is unavailable")))


def test_malformed_output_becomes_invalid_output_error():
    with pytest.raises(InputError, match="Invalid test output"):
        _call(QueueAIClient("not json"))


def test_schema_is_forwarded_to_the_client():
    client = QueueAIClient({"ok": True})
    assert _call(client, schema={"type": "object"}) == {"ok": True}
    assert client.schemas == [{"type": "object"}]


# --- each agent is wired to the shared plumbing ---------------------------


@pytest.fixture
def agents(snapshot, critic_result):
    """(factory, run, input_error, output_error, schema) for each agent."""
    return {
        "critic": (PlanCritic, lambda a, **kw: a.critique(snapshot, **kw),
                   PlanCriticInputError, PlanCriticError, CRITIC_SCHEMA),
        "repair": (RepairAgent, lambda a, **kw: a.propose(snapshot, critic_result, **kw),
                   RepairAgentInputError, RepairAgentError, REPAIR_SCHEMA),
    }


@pytest.mark.parametrize("name", ["critic", "repair"])
def test_agent_rejects_bad_rules_with_its_own_error(agents, name):
    factory, run, input_error, _, _ = agents[name]
    bad = [{"section": "General", "content": "Rule", "score": -1}]
    with pytest.raises(input_error, match="finite non-negative"):
        run(factory(QueueAIClient()), retrieved_rules=bad)


@pytest.mark.parametrize("name", ["critic", "repair"])
def test_agent_wraps_client_failures_with_its_own_error(agents, name):
    factory, run, _, output_error, _ = agents[name]
    with pytest.raises(output_error, match="TimeoutError"):
        run(factory(QueueAIClient(TimeoutError("provider details"))))


@pytest.mark.parametrize("name", ["critic", "repair"])
def test_agent_requests_its_structured_output_schema(
    agents, name, rules, valid_critic_payload, valid_repair_payload
):
    factory, run, _, _, schema = agents[name]
    response = valid_critic_payload if name == "critic" else valid_repair_payload
    client = QueueAIClient(response)
    # The critic payload cites rule sections, so they must have been retrieved.
    run(factory(client), retrieved_rules=rules)
    assert client.schemas == [schema]
