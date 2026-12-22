# PawPal Sentinel architecture

This guide is the map for reading the code: where each concern lives, how one
AI review flows through the system, and why it is built this way.

## Module map

```
app.py                          Streamlit UI (the only entry point outside the package)
src/pawpal/
  domain.py                     Owner / Pet / Task / Scheduler: the deterministic PawPal+ core
  persistence.py                Atomic JSON writes (temp file, fsync, os.replace); corrupt-file backup
  snapshot.py                   Frozen ScheduleSnapshot plus version hash; typed AI response models and strict from_dict parsers
  validator.py                  ScheduleValidator (deterministic trust boundary) and apply_approved_changes
  retrieval.py                  Keyword retrieval over data/care_rules.md (no AI, path-confined)
  sentinel.py                   PawPalSentinel orchestrator: review_plan / approve / reject
  run_log.py                    Allowlisted JSONL logging of runs and owner decisions
  _util.py                      Time, overlap and UTC helpers shared across modules
  ai/
    base.py                     AIClient protocol, strict JSON parser, secret-safe payload and error handling
    schemas.py                  JSON Schemas for provider-side structured output
    anthropic_client.py         Claude (Messages API, structured outputs, refusal fallback)
    gemini.py                   Gemini (system_instruction, JSON mode plus schema)
    factory.py                  create_ai_client(): picks the provider from the environment
  agents/
    common.py                   Shared agent plumbing: rule normalization and the model-call boundary
    critic.py                   PlanCritic: identifies issues only
    repair.py                   RepairAgent: proposes minimal time changes and may revise once
  evaluation/
    evaluate.py                 pawpal-eval: scenario harness (fixture or live)
    prompt_comparison.py        pawpal-compare: generic prompt vs specialized repair prompt
  data/care_rules.md            Project-controlled care rules (shipped inside the package)
```

## One review, end to end

```mermaid
sequenceDiagram
    actor Owner
    participant UI as app.py
    participant S as PawPalSentinel
    participant D as domain + snapshot
    participant R as retrieval
    participant C as PlanCritic
    participant P as RepairAgent
    participant LLM as Claude / Gemini
    participant V as ScheduleValidator
    participant F as data.json

    Owner->>UI: Generate AI Review
    UI->>S: review_plan(owner)
    S->>D: draft plan → frozen snapshot + version hash (notes excluded)
    S->>D: same-day conflicts, availability, capacity evidence
    S->>R: query built from structured evidence only
    R-->>S: ≤3 care-rule sections
    S->>C: critique(snapshot, evidence, rules)
    C->>LLM: generate_json(..., json_schema=CRITIC_SCHEMA)
    LLM-->>C: JSON → strict parse → CriticResult
    Note over S: every issue must match deterministic evidence
    S->>P: propose(snapshot, critic, rules)
    P->>LLM: generate_json(..., json_schema=REPAIR_SCHEMA)
    LLM-->>P: JSON → strict parse → RepairResult (critic-scoped task IDs only)
    S->>V: validate(snapshot, proposal)
    alt invalid on attempt 1
        S->>P: revise(with validator errors), then validate again
    end
    S-->>UI: AgentRun (AWAITING_OWNER_APPROVAL / HUMAN_REVIEW_REQUIRED / ...), logged
    Owner->>UI: Approve
    UI->>S: approve(owner, run)
    S->>D: rebuild snapshot; version must match (else STALE_PROPOSAL)
    S->>V: revalidate, then apply only preferredTime of "move" changes
    V->>F: atomic save; roll back every task time if anything fails
```

Nothing touches the live `Owner` until the approve step. Until then every
stage works on the immutable snapshot.

## Layers of defense for AI output

| Layer | Where | What it stops |
|---|---|---|
| Provider structured output | `ai/schemas.py`, passed by `agents/*` | Wrong shape, unknown enum values, disallowed actions |
| Strict JSON parsing | `ai/base.py: parse_model_json_object` | Prose around the JSON, duplicate keys, NaN, oversized or deeply nested output |
| Typed validation | `snapshot.py: CriticResult/RepairResult.from_dict` | Unknown task IDs, rule sections that were never retrieved, length and count limits |
| Evidence grounding | `sentinel.py: _unsupported_critic_issues` | Critic issues with no deterministic support (hallucinated conflicts) |
| Repair scope | `agents/repair.py` | Changes to tasks the critic did not flag |
| Deterministic validator | `validator.py: ScheduleValidator` | Moving fixed or medication tasks, bad times, outside availability, new conflicts |
| Human approval and staleness | `sentinel.py: approve` | Applying a proposal after the schedule changed, or approving twice (`run_id` registry) |
| Atomic apply | `validator.py`, `persistence.py` | Partial writes; any failure restores every task time |

The provider schema is the first gate, not the only one. Local validation
runs on every response even when a provider claims to enforce the schema.

## Privacy and safety decisions

- **Task notes never reach a model.** `ScheduleSnapshot` omits notes and pet
  medical or food fields, so payloads are built from the snapshot, never from
  live objects.
- **API keys never reach a prompt.** `serialize_prompt_payload` refuses a
  payload that contains the key, and SDK errors are reduced to short,
  credential-free messages.
- **Logs are allowlisted.** `run_log.py` records IDs, statuses, validator
  errors and per-call provider, model, latency and token counts. It never
  records prompt or response text.

## Provider abstraction

Agents depend only on the `AIClient` protocol:
`generate_json(system_prompt, payload, *, json_schema=None)`.
`create_ai_client()` reads `PAWPAL_AI_PROVIDER`, or falls back to whichever
API key is set. The Claude client checks `stop_reason` before reading content,
so a refusal or a `max_tokens` truncation becomes a controlled
`INVALID_AI_OUTPUT` and never a half-parsed proposal. Retries with backoff and
timeouts come from the SDKs. Adding a provider means one new client module and
one branch in the factory.

## Testing approach

- `tests/support/` holds the single fake client (`QueueAIClient`), builders
  and canned payloads.
- Shared helpers are unit-tested once (`test_agent_common.py`). A few tests
  parametrized over both agents prove each agent is wired to them.
- Provider clients are tested against stubbed SDK calls (`test_providers.py`),
  so the suite never touches the network.
- `test_regressions.py` pins every bug fixed in the v2 maintenance pass.
- `pawpal-eval --mode fixture` replays scripted scenarios through the real
  pipeline in CI.
