# ADR-036: A Step-by-Step Trace of One Agent Run

**Status:** Accepted (2026-12-02), Option A. Built (see *Built this way*).

**Builds on:** ADR-001 (own loop, "our own trace spans feed Project 5"), ADR-022 (the turn's
steps, the read-call budget), ADR-009 (the decision log), ADR-031 / ADR-032 (reviewer API and
console), ADR-034 (escalations queue), ADR-025 (`llm_calls`: tokens, cost, latency per call).

## Context

The brief: "every agent run traced step-by-step (which tools were called, in what order, with
what inputs/outputs) — this is what you'll show off in an interview." Today the data is
mostly stored, but nothing shows it, and one piece is missing:

| Stored today | Where |
|---|---|
| Each model call: turn, step, purpose, provider, model, attempts, outcome, tokens, cost, first-token and total latency | `llm_calls` |
| Each order lookup: order, time | `run_order_lookups` |
| Each policy decision: stage, outcome, rule ids, snapshots, who decided | `decisions` |
| What the customer saw: messages, replies, templates, pending review | `events` |
| **Which tool the model called at each step, with which arguments, and what came back** | **nowhere** |

The model's prompts and raw outputs are deliberately not stored (`llm_calls` keeps sizes only),
and this ADR keeps it that way: a trace view must not become a second copy of every prompt.

Constraints: no model-visible change (so no re-record); identity never in a tool argument
(ADR-020), so stored arguments carry none; customers never see a trace (it shows rule ids,
ADR-009 non-disclosure); zero budget, no new hosted service.

## Options Considered

### Option A: Record each tool step in our own table; a trace endpoint and a timeline page in the reviewer console — CHOSEN
- **How it works:**
  - A `turn_steps` table: run, turn, step, tool name, the arguments as canonical JSON (already
    identity-free by schema), the result's kind (`found`, `not_found`, `unavailable`,
    `malformed`, `proposal`, …) and size in bytes, and the time. Written by the loop beside
    `llm_calls`, best-effort like it (a failed trace write never fails a turn). Result bodies
    are not stored: order facts live in `orders`, and the trace says what kind came back.
  - `GET /runs/{run_id}/trace` (reviewer role): one time-ordered list merging `llm_calls`,
    `turn_steps`, `run_order_lookups`, `decisions` and `events` for that run, each entry
    shaped like a span (`kind`, `name`, `started_at`, `duration_ms`, `attributes`), with run
    totals (calls, tokens, cost, latency).
  - A Trace page in the reviewer console, linked from a review's detail and from each
    escalation: a vertical timeline (customer message → model call → tool → result → decision
    → reply), costs and latencies inline.
- **Pros:** shows exactly the brief's "which tools, in what order, with what inputs/outputs";
  reuses what's already stored; no new service or dependency; span-shaped entries are what
  Project 5 will ingest, so nothing is thrown away later; no prompt change, no re-record.
- **Cons:** one migration and a write per tool step; a hand-built timeline instead of a
  tracing product's UI (no search across runs, no flame graph); "outputs" are kinds and sizes,
  not bodies.
- **Cost/latency/complexity:** one table, one best-effort insert per step, one read endpoint
  (five indexed queries by `run_id`), one page.

### Option B: Self-hosted Langfuse — rejected
- **How it works:** instrument the loop with the Langfuse SDK; traces, generations and spans
  go to a Langfuse server.
- **Pros:** a mature trace UI, search across runs, cost dashboards, prompt management.
- **Cons:** Langfuse v3 runs Postgres, ClickHouse, Redis and object storage beside its web and
  worker processes: more to host than the whole agent, on a zero budget; it stores prompts and
  outputs by default, the thing this project deliberately doesn't; the policy decision log
  (rule ids, snapshots) isn't its model, so the view that matters most would still be ours.
- **Why we didn't use it here:** hosting cost and the prompt-storage default.
- **When it WOULD be the better choice:** a team with several LLM apps, a budget for hosting
  (or Langfuse Cloud), and a reason to keep prompts, e.g. prompt iteration by non-engineers.
  It's also Project 5's benchmark: that project builds this layer itself.

### Option C: OpenTelemetry spans to Jaeger or Tempo — rejected
- **How it works:** the OTel SDK emits a span per model call and tool step; a collector ships
  them to a tracing backend.
- **Pros:** the industry standard; any backend; latency waterfalls for free.
- **Cons:** another service to host and keep up; generic spans don't know a refund decision or
  a rule id, so reviewers would still need our view; traces live outside the database, so the
  decision log and the trace can't be joined in one query.
- **When it WOULD be the better choice:** many services in one request path, where
  cross-service latency is the question; and as Project 5's export format (Option A's
  span-shaped entries map onto it).

### Option D: A timeline from the existing tables only, no new recording — rejected
- **Pros:** no migration, no write path.
- **Cons:** can't say which tool the model called at a step or with what (only lookups and
  proposals leave a row); a step that was a malformed call or an escalate looks the same as a
  reply. It misses exactly the part the brief asks for.
- **When it WOULD be the better choice:** as a first slice if a migration were costly; here it
  isn't.

### Option E: Leave tracing to Project 5 — rejected
- **Pros:** no work now.
- **Cons:** this project's own interview demo has no trace; Project 5 would have nothing
  step-level to ingest from this agent.

## Decision

**Option A** (user sign-off 2026-12-02). Code only, no tokens, so it can be built while ADR-033 B's re-record runs, and
it doesn't touch any recording.

## Built this way

- **Migration 0010, `turn_steps`:** conversation, run, turn, `step` (the same number as
  `llm_calls.step`: the turn's n-th model call), `call_index`, tool, `arguments` (validated,
  identity-free; NULL exactly when the call was malformed, enforced by a check), `result_kind`,
  `result_bytes`, `created_at` (database default, exempt from the eval clock invariant like
  `llm_calls.created_at`). No foreign keys; the runtime role can't update or delete.
- **Result kinds:** a read tool's own `error` code (`not_found`, `unavailable`) or `ok`;
  `proposal` / `escalation` for a write call; `malformed` for any call in a malformed response
  (stored by name only). Bodies are never stored.
- **Recording:** `StepRecorder`, one short transaction per step batch, outside the turn's;
  a failure is logged as `turn_step_not_recorded` and never fails the turn.
- **`GET /runs/{run_id}/trace`** (reviewer role; 404 for a missing run) and a Trace page linked
  from a review's detail and from each escalation.
- **Where it differs from Option A's sketch:** not one merged, time-ordered list. Events and
  model calls carry no timestamps (only ids), and events carry no turn id, so the page shows the
  customer's events in their own order and the turns (model calls with their tool steps nested)
  in theirs, rather than interleaving them by a guess. The response is a span tree
  (run → turn → model call → tool step), which is what Project 5 needs anyway.
- **A bug the tests caught:** Python `None` in a JSONB column is written as the JSON value
  `null`, not SQL `NULL`, so every malformed step violated the check and, the write being
  best-effort, was dropped with only a warning. Fixed with `JSONB(none_as_null=True)`; the test
  that found it stays, and another asserts a failed write is logged.
- **Tests:** steps recorded with arguments and kinds (including `not_found` and `malformed`), a
  failed write never failing the turn and being logged, the endpoint's tree, decision, events
  and totals over real `llm_calls` rows, and its roles. Plant-verified: dropping read steps
  fails four tests; letting a write failure escape fails one. No model-visible change: eval
  replay matches every pin.

## Consequences

- A write per tool step (best-effort; a failure is logged and counted, never fails a turn).
- Reviewers can see every step of any run; customers can't (reviewer role, like the queue).
- The trace's span shape is a contract Project 5 will read; changing it later is a version bump.
- **Revisit if:** several services share a request path (then OTel export), or a hosted
  tracing product becomes affordable and prompts need to be kept (then Langfuse).

## Interview-ready summary

"Every run already logged its model calls with tokens, cost and latency, and every policy
decision with its rule ids, but not which tool the model called at each step. I added a small
steps table, written best-effort beside the call log, and a reviewer page that merges all of
it into one timeline: message, model call, tool and arguments, result kind, decision, reply. I
didn't self-host Langfuse because its v3 stack is bigger than the agent itself and it stores
prompts by default, which this project deliberately doesn't. The entries are span-shaped, so
the observability project can ingest them later without a rewrite."
