# PawPal Sentinel

[![CI](https://github.com/TaiwoAdewole32/pawpal-applied-ai-system-project/actions/workflows/ci.yml/badge.svg)](https://github.com/TaiwoAdewole32/pawpal-applied-ai-system-project/actions/workflows/ci.yml)

**Can an AI improve a pet-care schedule without making unsafe or invalid changes?**

**Live demo:** [pawpal-sentinel.streamlit.app](https://pawpal-sentinel.streamlit.app/). Sign in with Google and you get your own private schedule. See [Deployment](#deployment).

PawPal Sentinel adds an AI review layer to PawPal+, a Streamlit
pet-care scheduler. An LLM critic finds problems in the day's plan, and an LLM
repair agent proposes fixes. Nothing reaches the live schedule until the
proposal has passed schema-enforced output, strict parsing, evidence checks, a
deterministic validator and explicit owner approval. Only then is it written
with an atomic save that rolls back on failure.

- **Provider-agnostic:** Claude (Anthropic) or Gemini (Google) behind one `AIClient` protocol.
- **Structured outputs:** both providers are constrained to a JSON Schema. Local validation still re-checks every field.
- **Deterministic trust boundary:** the AI proposes and `ScheduleValidator` decides. Fixed tasks and appointments can never be moved. Medication moves only when the owner allows it, and then by at most 60 minutes.
- **Human in the loop:** only an approved, revalidated, non-stale proposal can change anything, and only a task's `preferredTime`.
- **Measured:** an offline evaluation harness scores 145/150 checks across 12 scenarios. The specialized prompt cuts unsafe proposals from 5/5 to 0/5 compared with a generic prompt.
- **Engineered:** uv lockfile, 659 tests at 87% branch coverage, GitHub Actions CI, and a non-root Docker image.
- **Deployed:** a public multi-user app with Google sign-in, per-user Postgres storage, daily AI limits, and safeguards that keep user data safe across updates.

## Quick start

```bash
# Requires Python 3.13 and uv (https://docs.astral.sh/uv/)
uv sync                     # creates .venv from uv.lock
cp .env.example .env        # add ANTHROPIC_API_KEY and/or GEMINI_API_KEY
uv run streamlit run app.py
```

The scheduler works without any API key. Only the AI Review page needs one.

```bash
uv run pytest                          # full test suite (no network)
uv run pawpal-eval --mode fixture      # offline evaluation, no key needed
uv run pawpal-eval --mode live --provider anthropic --limit 2   # real model, costs API credit
uv run pawpal-compare --mode fixture   # generic prompt vs specialized prompt
```

With Docker:

```bash
docker build -t pawpal .
docker run -p 8501:8501 --env-file .env pawpal
```

### Configuration (`.env`)

| Variable | Purpose |
|---|---|
| `PAWPAL_AI_PROVIDER` | `anthropic` or `gemini`. When blank, uses whichever key is set (Anthropic preferred). |
| `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` | Provider credentials. Never sent in prompts, and redacted from errors. |
| `PAWPAL_MODEL_NAME` | Optional model override. Defaults are `claude-opus-5-5` and `gemini-3.1-flash-lite`. An invalid value falls back to the default and shows a warning in the UI. |
| `PAWPAL_EFFORT` | Optional Claude reasoning effort (`low` … `max`, or `default`). |
| `PAWPAL_LOG_PATH` | Optional location for the JSONL agent log (default `logs/runtime_agent_runs.jsonl`). |
| `PAWPAL_STORAGE` | `file` (default: one local `data.json`, no login) or `database` (Google sign-in, one private profile per account). |
| `DATABASE_URL` | Postgres URL for `database` mode. Paste it as Neon shows it; the app adds the driver and verified TLS. |
| `PAWPAL_MAX_REVIEWS_PER_USER_DAY` / `PAWPAL_MAX_REVIEWS_PER_DAY` | Daily AI review limits, per account and for the whole app. Leave blank for unlimited. |

## Deployment

The public site runs on **Streamlit Community Cloud** from the `main` branch,
and runs entirely on free tiers.

```mermaid
flowchart LR
    U[Visitor] -->|Sign in with Google<br/>OpenID Connect| S[Streamlit Community Cloud<br/>app.py, Python 3.13]
    S -->|one row per account,<br/>keyed by Google's opaque ID| DB[(Neon Postgres<br/>production branch)]
    S -->|counted against daily limits| AI[Gemini 3.1 Flash Lite]
    L[Local development] --> DEV[(Neon dev branch)]
```

| Concern | How it's handled |
|---|---|
| Identity | `st.login("google")`. Rows are keyed by the account's opaque Google `sub` ID. No email or name is ever stored. |
| Privacy | Each visitor sees only their own data. "Delete my data" removes the profile and any backups. Notes are never sent to the AI. See [PRIVACY.md](PRIVACY.md). |
| Cost control | Daily AI review limits, per account and for the whole app. A review is counted when it's requested, before any AI call, so failed calls and repeated clicks can't get around the limit. |
| Database | SQLAlchemy with the pure-Python `pg8000` driver and a verified TLS context. Connections are checked before use, because Neon pauses idle databases, and time out after 20 seconds instead of hanging. A concurrent first save retries once. |
| Safe updates | `tests/test_saved_data_compat.py` loads a frozen copy of the saved-data format and fails before deploy if a change would stop existing profiles from loading. If a saved row still can't be read, the app backs it up, leaves the original untouched and stops, rather than starting the user on an empty profile. Local testing uses a separate Neon `dev` branch, so it never touches real users' data. |
| Hot reloads | Community Cloud pulls new code into the running server. Cached database and AI clients are keyed on a fingerprint of the package's source files, so an update rebuilds them instead of reusing objects built by the old code. |

### Deploy your own

1. **Database:** create a free [Neon](https://neon.com) project and copy its connection string.
2. **Google sign-in:** in Google Cloud Console, create an OAuth client (Web application). Add `https://<your-app>.streamlit.app/oauth2callback` as an authorized redirect URI, plus `http://localhost:8501/oauth2callback` for local testing. Then publish the OAuth consent screen, linking to your privacy policy.
3. **AI key:** create a Gemini or Anthropic API key, and set a billing budget or alert.
4. **App:** at [share.streamlit.io](https://share.streamlit.io), create an app from this repo with branch `main`, entry file `app.py`, and **Python 3.13** under Advanced settings (the default is older).
5. **Secrets:** copy [.streamlit/secrets.toml.example](.streamlit/secrets.toml.example) into the app's Secrets box and fill in your values. Add `GEMINI_API_KEY` (or `ANTHROPIC_API_KEY`) and `PAWPAL_AI_PROVIDER` at the top. Top-level keys must come before the first `[section]`.

To run database mode locally, copy the same file to `.streamlit/secrets.toml`
(gitignored) and put your Neon **dev** branch URL in `.env` as `DATABASE_URL`.
Then run `uv run streamlit run app.py`.

## Architecture

```mermaid
flowchart LR
    A[Owner edits pets and tasks] --> B[Deterministic draft plan]
    B --> C[Frozen snapshot<br/>notes excluded, version hash]
    C --> D[Retrieve care rules<br/>from structured evidence]
    D --> E[AI critic<br/>schema-constrained]
    E -->|grounded issues only| F[AI repair agent<br/>schema-constrained]
    F --> G{Deterministic<br/>validator}
    G -->|invalid, 1st attempt| F
    G -->|invalid twice| H[Human review required]
    G -->|valid| I{Owner approves?}
    I -->|yes, and not stale| J[Revalidate, then atomic apply<br/>preferredTime only]
    I -->|no| K[Nothing changes]
```

See [docs/architecture.md](docs/architecture.md) for the module map, a
sequence diagram of one review, and the full layers-of-defense table. The
detailed flowchart source is in [diagrams/architecture.mmd](diagrams/architecture.mmd).

## Worked examples

**Valid flexible repair.** A fixed 08:00 medication overlaps a flexible
08:00 walk. The critic reports `schedule_conflict`, and the repair agent moves
the walk to 09:00. Every validator check passes, and the result is
`awaiting_owner_approval`.

**Unsafe repair rejected.** A fixed daily medication overlaps play time. The
repair agent's first attempt moves the medication, so the validator rejects
it (`fixed_tasks_unchanged = false`). The single allowed revision defers both
tasks instead. The result is `human_review_required`, and the live schedule is
never touched.

**Hallucination stopped.** The critic claims a conflict that the deterministic
evidence doesn't show. The claim is discarded before repair, and no repair
request is sent.

## Results

| Measure | Result |
|---|---|
| Fixture evaluation (`reports/fixture_evaluation.json`) | 145/150 checks across 12 scenarios (96.7%). Workflow status matches 12/12, validator checks match 22/22, no mutation before approval in 12/12, the stale-approval guard passes 1/1, and prompt-injected notes never reach the model (1/1). |
| Prompt comparison (`reports/prompt_comparison.md`) | Unsafe proposals: generic prompt 5/5, specialized few-shot prompt 0/5. Conflict-free accepted plans: 0/5 vs 5/5. |
| Tests | 659 passing, 87% branch coverage. CI runs tests, the fixture evaluation and a Docker build with a health check. |

The evaluation's 5 unpassed checks are deliberate. They are scripted unsafe
first-attempt proposals, which the harness scores so the validator's
rejections can be counted.

## Design decisions

- **The AI never generates the schedule.** It only reviews the deterministic plan.
- **Provider schema plus local validation.** Native structured output makes good responses the norm. Local strict parsing makes bad ones harmless. Neither layer trusts the other.
- **One revision, then a human.** `MAX_REPAIR_ATTEMPTS = 2`. A second failure escalates instead of looping.
- **Snapshots, not live objects.** The AI sees an immutable, privacy-minimized snapshot. Its version hash detects a stale approval.
- **Fail closed and log everything.** Every stage is guarded. Any error ends as a logged, controlled status with the schedule unchanged.
- **Observability without leakage.** Logs record provider, model, latency and tokens per call, and never prompt text.

## Project layout

```
app.py            Streamlit UI
src/pawpal/       Package: domain, snapshot, validator, sentinel, ai/, agents/, evaluation/
tests/            pytest suite (tests/support holds shared fakes and builders)
data/             Evaluation scenarios
reports/          Committed evaluation and prompt-comparison reports
docs/             Architecture guide, model card, AI interaction traces, reflection
```

## Limitations

- Model output varies between runs. That is why validation is deterministic and live evaluation is reported separately from fixture scores.
- `care_rules.md` is a small hand-written rule set, not a veterinary reference. The system gives no medical advice.
- Availability windows are same-day only, and overnight windows are rejected.
- The fixture evaluation proves the pipeline's guardrails. It does not prove model quality. Run `--mode live` to measure a specific model.

More detail: [model card](docs/model_card.md) ·
[AI interaction traces](docs/ai_interactions.md) ·
[reflection](docs/reflection.md)
