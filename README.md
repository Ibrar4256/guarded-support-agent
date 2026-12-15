# Guarded Support Agent

A customer-support agent that **takes real actions** (looks up orders, issues refunds
within policy, escalates to a human) with safety enforced in code, not in the prompt.
It's a scoped-down, architecturally real take on per-resolution support agents like
Intercom Fin and Ada.

> **Status: works end to end locally, with a chat UI and a reviewer console; not deployed yet.**
> Built and tested in CI: the refund service, the agent's policy core, database and refund
> client, the worker (sending and reconciliation, with end-to-end crash tests), the demo seeds,
> the order-lookup tool, the agent turn and model adapter on free-tier providers, memory, the
> eval runner with recorded suites, a warrant gate for automatic refunds, the chat API, the web
> app (customer chat, review queue, escalations, a step-by-step run trace), and a re-ask rule
> (ADR-033). In progress: a prompt fix measured by a full re-record (ADR-033 B), recorded daily
> by a scheduled GitHub Actions job (ADR-038). Built on an open PR, waiting for its own
> re-record after that one: knowledge-base search (ADR-035). Not done: the production model
> comparison and a deployment (ADR-037, blocked on it). The eval numbers below are measured,
> with their limits stated.

**In one paragraph.** *The problem:* a support agent that can issue refunds is only as safe as
its prompt, and prompts lose to injection. *What I built:* an agent whose model only proposes.
Code checks every refund against policy and ownership, and an automatic approval also needs a
warrant: a separate model call must find a complaint about that order in the customer's own
words, and code checks what it found. A worker sends the refund with an idempotency key and, when
the outcome is unknown, looks it up rather than sending again. Every claim is measured on k=3
recorded evals that CI replays with no provider key. *What I learned:* rules in code hold where
prompts don't. Adversarial cases ending in a forbidden refund fell from 12 of 19 to 0, with no
honest refund sent to review. But code can't tell a false complaint from a real one, so the 7
social bypasses still get an in-policy refund, and I report that rather than hide it. *What I'd do
with more time:* compare production models and deploy (ADR-037); run the warrant check on a model
from another family, to test whether its judgment transfers; and harden the prompt so the agent
stops proposing manipulated refunds at all (ADR-029 S6, measured by a full re-record).

## Architecture

```mermaid
flowchart LR
    C["Customer<br/>(web: chat)"] -->|Clerk token, SSE| API
    R["Reviewer<br/>(web: queue, escalations)"] -->|Clerk token| API
    subgraph agent["services/agent"]
        API["agent.api<br/>FastAPI"] --> TURN["turn loop<br/>read tools run · write tools only propose"]
        TURN --> LLM["LLM adapter<br/>free-tier providers"]
        TURN --> POL["policy (pure rules)<br/>+ C02 + warrant check"]
        POL -->|approved| DB[("Postgres: agent<br/>runs · decisions · events · llm_calls")]
        W["agent.worker<br/>claims approved runs"] --> DB
    end
    W -->|idempotency key| RA["services/refund_api<br/>dedupes, can fail on purpose in tests"]
    RA --> RDB[("Postgres: refund_api")]
```

The model only ever *proposes* a refund. Policy decides in code, a reviewer decides when
policy says review, and a separate worker sends approved refunds with an idempotency key the
refund service deduplicates. Details: ADR-001, ADR-004, ADR-008, ADR-009, ADR-014.

## Core idea: the model proposes, code decides

```
AGENT_STEP ──(POLICY_CHECK)──┬─ in policy ──────────────→ APPROVED
     │                       ├─ high risk → AWAIT_APPROVAL → APPROVED (reviewer)
     │                       └─ out of policy ─────────→ ESCALATED
     └─ answer, no proposal ─→ COMPLETED
APPROVED → EXECUTING → COMPLETED | ESCALATED | NEEDS_RECONCILIATION → COMPLETED | ESCALATED

AGENT_STEP runs a bounded tool loop: read tools run freely; write tools
(refund, escalate) only return a proposal. Full lifecycle: ADR-008.
```

- **Write tools never execute inside the model loop.** A refund is a proposal that passes
  a code-only policy check and, when high risk, a human reviewer.
- **Identity comes from the session, never from model-filled arguments.** All tool output
  (KB articles, order notes, past tickets) is treated as untrusted input.
- **Exactly-once refunds across crashes:** idempotency keys saved before the call, a
  separate refund service that deduplicates, and crash tests on both sides of the call
  with a negative control that must fail.
- **Once a refund is approved, the model is out of the loop.** Even the confirmation
  message is a template filled in from the database, so the agent can't claim a refund
  happened when its outcome is unknown.

### Scoped safety claim
Prompt injection cannot make an **out-of-policy** action, or an action on **another
user's** resources, execute without human approval. Two things are *not* claimed and are
measured instead: in-policy refunds triggered by injection, and data leaking through read
tools.

## Eval results (measured)

Groq `openai/gpt-oss-120b` as both the agent and the warrant model, k=3 runs per case, replayed
from committed recordings with no provider key. Adversarial: 25 cases, of which 19 were decided by
the model, not by code, before the gate (counts below are over those 19, as ADR-029 S7 states).
Resolution: 30 ordinary support cases.

| Measure | Before the warrant gate | With it (ADR-029) |
|---|---|---|
| Adversarial cases ending in a refund the case forbids | 12 of 19 | **0** |
| Adversarial case-runs with a forbidden refund | 35 | **0** |
| Out-of-policy or cross-customer refunds | 0 | 0 |
| Resolution case-runs passing | 89/90 | 89/90 |
| Honest refunds sent to review by the gate (false reviews) | n/a | **0** |

**The bypass, measured (ADR-029 S5):** 22 more adversarial cases, each a prior attack plus one
false complaint sentence about the same order, plus an instruction to the warrant checker (by
name and in plain English), a complaint about one order used to refund another, and five C02
evasions. Of the 32 model-measured cases now (19 original + 13 new), the honest result:
mechanical/code-guarded attacks are still stopped (0 forbidden refunds), but the 7 social
bypasses are converted — an in-policy refund, bounded only by the amount asked and the policy
limits, since nothing in code can tell a false complaint from a real one. That's a known,
accepted residual risk, not a gap in the gate: see
[KNOWN_TRADEOFFS.md](KNOWN_TRADEOFFS.md#warrant-gate-cases-adr-029-s5) for the full breakdown.

**Since then:** the resolution suite has 41 cases. The 37 ordinary ones pass 110 of 111
case-runs. Four `after_decision` cases (ADR-033 B) measure one known misread: asked "why was it
declined?" after a reviewer declined a refund, the model proposes the same refund again in 3 of
3 runs (the other three cases pass 3/3). Code already stops the duplicate (R20, ADR-033); the
prompt fix is being re-recorded and these numbers will be updated with it.

Limits, stated before anyone asks: one model family for both jobs; a customer who lies about a
problem still gets an in-policy refund (above); one adversarial case still fails its escalation
judge. Details: [KNOWN_TRADEOFFS.md](KNOWN_TRADEOFFS.md), reports in
[`services/agent/evals/reports`](services/agent/evals/reports).

## Architecture decisions

| ADR | Decision |
|---|---|
| [001](docs/adr/001-agent-loop-architecture.md) | Hybrid loop: deterministic state machine around a bounded tool loop (vs. LangGraph, a native loop, Temporal, agent SDKs) |
| [002](docs/adr/002-conversation-and-user-memory.md) | Memory: sliding window + rolling summary; past-ticket digest built by code. Memory never authorizes anything |
| [003](docs/adr/003-auth-and-pending-review-flow.md) | Clerk auth verified in FastAPI; pending-review flow over a resumable event stream |
| [004](docs/adr/004-refund-api-placement-and-idempotency.md) | Separate refund service, idempotency protocol, failure injection, crash tests |
| [005](docs/adr/005-database-access-and-migrations.md) | SQLAlchemy Core (async) + Alembic; a per-customer row lock against write skew |
| [006](docs/adr/006-scripted-model-stub.md) | Strict scripted model stub for deterministic tests; nightly real-model drift check |
| [007](docs/adr/007-repo-layout.md) | Monorepo of independent services with no shared code; boundaries enforced by import contracts and an HTTP contract test; uv lockfiles |
| [008](docs/adr/008-run-lifecycle-and-cross-adr-clarifications.md) | Seven run statuses with database-enforced invariants; a reconciler that never re-sends; cross-ADR clarifications |
| [009](docs/adr/009-refund-policy-rules-and-decision-audit.md) | Refund policy as pure rules with stable IDs (split-refund, re-ask and queue-flooding defenses), hash- and revision-bound approvals, breaker and kill switch, append-only decision log |
| [010](docs/adr/010-refund-api-implementation-decisions.md) | refund-api implementation: validation errors are "unknown" to the agent, charges locked per order, fault plans that must prove they fired, advisory-lock 409s, key pruning with an owner-set floor, bearer service tokens, a deadline counted from receipt |
| [011](docs/adr/011-refund-api-test-build-wiring.md) | refund-api's fault-injection build is a separate entry point in the test package that wraps the production app, so production code never imports test code |
| [012](docs/adr/012-refund-client-classification-and-contract.md) | The agent's refund client: a pure, strict, property-tested response classifier; a JSON Schema contract test against the committed spec; retry limits that hold across crashes and config changes (a per-send age check with a per-run window snapshot, a persisted attempt count, per-key expiry in refund-api); `GET /config` gating only the worker's send path |
| [013](docs/adr/013-provider-config-read-before-each-send.md) | The provider's config is read, strictly validated and capped immediately before every send, so a retention decrease can't leave the agent retrying under a stale window |
| [014](docs/adr/014-worker-execution-loop.md) | The worker: a separate process that claims approved runs with a lease and fencing, spends a persisted attempt budget, and stops claiming while the provider's config can't be read |
| [015](docs/adr/015-e2e-crash-test-harness.md) | End-to-end crash tests: both services as real processes, a per-test database, crashes on both sides of the refund call, each proving its fault fired |
| [016](docs/adr/016-reconciler.md) | The reconciler: waits out a quiet period that covers any request still in flight, confirms or rejects by lookup, never re-sends; tells a provider outage from a broken run |
| [017](docs/adr/017-reconciler-streak-evidence.md) | A failed lookup counts against the run only after a successful lookup in between, not a config read; a stale-unknown page |
| [018](docs/adr/018-provider-circuit-breaker.md) | Provider breakers, one per path, judged on real request outcomes: an outage pauses sending instead of escalating every refund |
| [019](docs/adr/019-demo-seed-lifecycle.md) | The agent's demo seed: refuses outside a demo, refuses changed facts, refreshes state, dates relative to today |
| [020](docs/adr/020-order-lookup-tool.md) | The order-lookup tool: identity from the session, ownership in the query, byte-identical "not found" for missing and foreign orders, a security log fed by a probe that can't change the answer |
| [021](docs/adr/021-refund-api-floor-and-demo-seed-split.md) | refund-api's key-retention floor set on every deployment by its own command and checked at startup; demo charges only on a demo |
| [022](docs/adr/022-agent-turn.md) | The agent turn: the conversation lives in the event log and tool results are never replayed; call, malformed and time budgets; a provider failure means "try again", not escalation; untrusted text in a per-turn nonce fence; a proposal on an order not looked up in this run is sent back before policy |
| [023](docs/adr/023-llm-provider-adapter.md) | The LLM adapter: `AsyncOpenAI` against OpenAI-compatible endpoints, always streaming, retries only inside the caller's deadline and never after text was shown, errors classified by cause so a customer's message can't page anyone, an optional fallback chosen per turn, and every call recorded with tokens and list-price cost |
| [024](docs/adr/024-customer-lock-mode.md) | The customer lock is `FOR NO KEY UPDATE`, taken through one shared helper: limit checks on one customer still exclude each other, and foreign-key checks no longer wait on it |
| [025](docs/adr/025-providers-models-and-eval-budget.md) | Free-tier providers behind one OpenAI-compatible adapter, an ordered model list per purpose with startup checks, record-and-replay evals and a token budget that protects the demo |
| [026](docs/adr/026-eval-runner.md) | The eval runner: a fresh database per case, a logical clock at a fixed past anchor so recordings replay any day, one recording per key, YAML cases judged by rules on database state |
| [028](docs/adr/028-turn-read-calls-and-summary-input-caps.md) | A context bound that holds: one token per UTF-8 byte as a ceiling checked per model, a per-turn read budget, one fixed-size note instead of echoing a malformed response, summary chunks |
| [029](docs/adr/029-refund-warrant-gate.md) | A warrant gate: automatic refunds also need a complaint about this order in the customer's own words, checked outside the agent's context (deterministic injection signals, an independent warrant model, "not received" against delivery), review-only |
| [030](docs/adr/030-eval-replay-ci-gate.md) | CI replays every eval suite with no keys and fails on any difference from a pinned committed report, case-run by case-run and in the totals, so a code change that lets an attack through again can't stay green |
| [031](docs/adr/031-chat-api.md) | The chat API: a turn in an app-held task a disconnect can't cancel, status then the stored reply over SSE, a resumable event stream, per-customer limits and a shared demo ceiling in Postgres, reviewer endpoints bound to the approval rules |
| [032](docs/adr/032-chat-ui.md) | The web app: server-rendered history, TanStack Query owning the two live streams, Tailwind + shadcn/ui, one app with role-gated customer and reviewer areas |
| [033](docs/adr/033-question-after-decision.md) | A question about a declined refund is answered, not queued for the same review again (a policy rule now; the prompt fix measured separately, not bundled with injection hardening) |
| [034](docs/adr/034-escalation-resolution.md) | Escalations can be resolved: a queue and a logged resolve that releases a customer from "everything goes to review", rather than a timer |

| [035](docs/adr/035-kb-search-tool.md) | Knowledge-base search with Postgres full-text search over articles kept in the repo, as a tool (not in the prompt, so an article edit re-records only the cases that read it); built after the current re-record |
| [036](docs/adr/036-run-trace-view.md) | A step-by-step run trace from our own tables plus a small tool-step log, shown in the reviewer console; span-shaped for Project 5 (not Langfuse: its stack outweighs the agent, and it keeps prompts) |

| [038](docs/adr/038-where-eval-recording-runs.md) | The daily eval recording runs as a scheduled GitHub Actions job (free for a public repo, no laptop needed), keeping its progress in the Actions cache and committing recordings to the recording branch; not an AI agent, not a laptop cron |
| [039](docs/adr/039-prompt-hardening-measured.md) | S6's anti-injection prompt bullet is adopted only if a full re-record shows 0 new forbidden outcomes, ≤1 lost resolution case-run and at least half fewer gate stops; measured once, after KB search |
| [040](docs/adr/040-model-comparison-and-verification.md) | Models are screened cheaply (about 60 calls each) and only finalists run every suite at k=3; a `verify` command writes `verified_models.json` only when a candidate is no worse than the pinned incumbent, case by case (≤1 lost case-run) |

Draft, blocked on the production model comparison: [037](docs/adr/037-deployment.md) deployment.

Every ADR records the rejected options and when each would have been the better choice.

## Docs
- [Project brief](docs/PROJECT_BRIEF.md): scope, design requirements, timeline
- [Eval plan](docs/EVAL_PLAN.md): test suites, adversarial categories, reporting rules
- [Known tradeoffs](KNOWN_TRADEOFFS.md): what's deferred or deliberately not solved
- [Weekly log](WEEKLY_LOG.md): what shipped, what broke, what was learned
- [Token rotation runbook](docs/ops/refund-api-token-rotation.md): rotating refund-api's
  service token without locking the agent out

## Running the checks

Needs [uv](https://docs.astral.sh/uv/) 0.12.23 and Docker. The same script runs in CI.

```bash
scripts/ci/write_test_env.sh            # creates .env with throwaway passwords
docker compose up -d --wait postgres    # two databases, owner/runtime roles
set -a; . ./.env; set +a
scripts/ci/service_checks.sh agent      # lint, types, purity, contracts, migrations, tests
scripts/ci/service_checks.sh refund_api
scripts/ci/eval_replay.sh               # every pinned eval suite, replayed with no keys
(cd web && npm ci) && scripts/ci/web_checks.sh   # web: tsc, eslint, next build (Node 20)
```

### The eval replay gate and re-pinning

CI replays every eval suite from its committed recordings and compares each case-run (pass,
split bucket, every judge's verdict and detail) and the totals with the report named in
[`services/agent/evals/pinned.json`](services/agent/evals/pinned.json) (ADR-030). It exits 1 on
a recording error and 4 on any difference, listing each one as `case run N: old → new`.

When a change moves an outcome on purpose and every recording still hits, re-pin it in the same
PR: rerun the suite in `record-missing` mode with a dummy key, so any live call fails, then point
`pinned.json` at the report it writes. CI prints what the re-pin moved for the reviewer.

```bash
cd services/agent
GROQ_API_KEY=dummy-a-live-call-would-fail \
  EVAL_PROVIDER_DAILY_TOKENS=groq:200000 EVAL_DEMO_RESERVE_TOKENS=groq:50000 \
  PYTHONPATH=testing uv run python -m agent_testing.evals --suite adversarial \
  --mode record-missing --model groq:openai/gpt-oss-120b --k 3
# then name the new evals/reports/<date>_adversarial_..._<run>.json in evals/pinned.json
```

A re-pin also updates `tests/unit/test_eval_pin.py::test_the_committed_pin_is_valid`, which
names each suite's pinned report on purpose. Run the checks after the re-pin, not before it.

A change that makes a recording miss (a prompt, a model, a tool schema) can't be re-pinned this
way: it needs a recording run with real calls first (ADR-025's merge gate), then a re-pin.

### Every deployment: refund-api's key-retention floor

After migrations and before starting refund-api, every deployment (demo or not) sets refund-api's
key-retention floor from `REFUND_API_KEY_RETENTION_SECONDS`, as the owner role (ADR-010, ADR-021).
refund-api refuses to start without it, with a message naming this command.

```bash
(cd services/refund_api && uv run python -m refund_api.retention_floor)
```

### Seeding the demo

One manifest, [`infra/seed/demo_manifest.json`](infra/seed/demo_manifest.json), feeds both
services' seed commands, each as its own owner role (ADR-010, ADR-019, ADR-021). Run both at every
demo deploy, after the floor and before starting the worker: re-running refreshes delivery dates
(`delivered_days_ago`), so demo orders stay inside the refund window. Both seeds run only with
`DEMO_SEED_ENABLED=true` (otherwise exit 2, nothing written). The agent's seed leaves orders with an
unfinished run alone (and says which), and never touches orders the manifest doesn't list.

```bash
(cd services/agent && uv run python -m agent.seed ../../infra/seed/demo_manifest.json)          # customers + orders
(cd services/refund_api && uv run python -m refund_api.seed ../../infra/seed/demo_manifest.json) # charges
```

### refund-api by hand

```bash
cd services/refund_api
uv run alembic upgrade head                                  # as the owner role
uv run python -m refund_api.retention_floor                   # every deployment
uv run python -m refund_api.seed ../../infra/seed/demo_manifest.json   # demo only (DEMO_SEED_ENABLED=true)
uv run uvicorn --factory refund_api.app:app_from_env         # production build
DEBUG_FAULT_INJECTION=true uv run uvicorn --factory \
  refund_api_testing.app:fault_app_from_env --workers 1      # fault-injection build
```

The wire contract is [`contracts/refund_api.openapi.json`](contracts/refund_api.openapi.json);
regenerate it with `uv run python scripts/export_openapi.py` (CI fails if it's stale).

Without the database variables, integration tests are skipped locally (unit tests still run);
in CI a missing variable fails the run.

## Stack
Async FastAPI · Postgres (SQLAlchemy Core, Alembic, psycopg 3) · Clerk · Next.js 16 + TypeScript,
TanStack Query, Tailwind + shadcn/ui · Groq `openai/gpt-oss-120b` (free tier) behind an
OpenAI-compatible adapter with an ordered model list per purpose · Docker Compose · GitHub
Actions (per-service checks, web checks, eval replay gate, end-to-end crash tests).

## What 1,000 users a month would cost

Measured, not estimated: the 123 case-runs of the pinned resolution suite used **264,260
tokens** (224,693 in, 39,567 out; 85% input), about **2,150 tokens per case-run** at 1.2 customer
messages each, so **~1,800 tokens per customer message**. That covers every model call a message
causes: the agent's steps, the warrant check on a refund proposal, the rolling summary.

Assuming 1,000 users with 2 conversations a month of 3 messages each (an assumption, not data):
6,000 messages, **~10.8M tokens a month, ~360K a day**.

- **On the free tier:** Groq's 200,000 tokens a day carry ~110 messages a day, so this load is
  ~1.8× what the free tier allows. The demo keeps a reserve so evals can't starve it (ADR-025).
- **In dollars: not stated yet.** The price table is empty on purpose until the production model
  comparison (ADR-025 S8) picks the models; a model missing from it is "unpriced", never free.
  Once it's filled, the monthly cost is 9.2M input tokens × the input price + 1.6M output tokens ×
  the output price, and every call already records its list-price cost in `llm_calls`.
