# ADR-031: The Chat API — What the Customer Sees While a Turn Runs, and Who Pays for It

**Status:** Accepted (2026-11-30), all four recommendations as proposed. Not built.

**Locked 2026-11-30.** No further revisions; issues found from here on are fixed in code
and tests, or recorded in a new ADR that supersedes this one.

**Builds on:** ADR-003 (Clerk; FastAPI verifies every token; roles; the turn stream ends at
`AWAIT_APPROVAL`; a resumable per-conversation event stream with `Last-Event-ID`; `fetch`-based
SSE with a Bearer header; a maximum stream lifetime; compare-and-set approval and expiry),
ADR-008 (a turn is driven by the request that carries the customer's message, under a turn
lease; 409 "a reply is in progress"), ADR-009 (approval rules A01–A03, 409 on a stale review),
ADR-022 (one function per customer message; text sent with tool calls is interim and not saved;
"streaming is layered on in its own ADR without changing the turn's steps"), ADR-024 (the HTTP
status for a lock timeout at turn start "belongs to the chat API"), ADR-025 (a per-provider
demo reserve of model tokens). It decides only what those leave open.

## Context

The agent can run a customer's message end to end, but only from tests and the eval runner:
there is no HTTP layer (`agent/api/` is planned in ADR-007 and empty). The chat UI and the
reviewer console (next step) need a contract. Most of it is already decided; four things are
not:

1. **What the customer sees while a turn runs.** The provider adapter can stream text deltas
   (`on_text`), but the turn doesn't pass them on, and ADR-022 left interim text to this ADR.
   The danger is specific: a model response can carry text *and* a tool call ("I've refunded
   you" plus `propose_refund`), and the code then decides something else (review, W01, R07).
   Text shown before the code decides is a promise the code didn't make.
2. **What happens to a turn when the customer's connection drops.** A turn makes up to six
   model calls (`TURN_MAX_MODEL_CALLS`), each about 1 s at p50 and 2 s at p95 on Groq
   gpt-oss-120b (measured 2026-11-30), under a 60 s deadline and a 30 s lease. Tabs close and
   phones switch networks mid-turn.
3. **How the per-conversation event stream learns of new events** (ADR-003 left polling vs
   `LISTEN/NOTIFY` open). Events are written by three kinds of process: the turn, a reviewer's
   action, and the worker's refund outcome.
4. **Rate limits on a shared free budget.** The demo runs on free tiers. One conversation of
   an eval case costs about 2,900 model tokens with the warrant check (151,610 tokens for 53
   case-runs, 2026-11-30). The eval configuration keeps 50,000 tokens a day per provider for the
   demo, so roughly 17 such conversations a day exhaust it, and one script can do that in
   minutes, for every visitor.

Constraints: a public demo link; free tiers only; one person maintaining it; the safety model
(identity from the session, never the model; code decides refunds) must hold through the API.

## Options Considered

### Part 1 — What the customer sees while a turn runs

#### Option A: Step status, then the saved reply as one event — CHOSEN
- How it works: the turn emits transient `status` events at points the code controls ("looking
  up ord_…", "checking the refund"), then the events the turn stored, once they're committed:
  its `reply` (the model's text from a response with no tool calls, or a template:
  `processing`, `awaiting_review`, `needs_person`, `try_again`, `rephrase`) and, when a refund
  goes to review, the `pending_review` event. Model text is never sent before the code has
  accepted it; interim text is never sent at all.
- Pros: nothing reaches the customer that the code didn't decide; the stream shows exactly what
  the database will show on reload; the status events give the "it's working" feedback that
  token streaming gives, at the moments that take time (lookups, the warrant check).
- Cons: the reply appears all at once, about a second after the last model call starts, instead
  of word by word; a long free-text answer feels slower.
- Cost/latency/complexity profile: low; one callback from the turn's existing steps.

#### Option B: Token-by-token streaming of every model response — rejected
- How it works: pass `on_text` through the turn and forward every delta as it arrives.
- Pros: the lowest time to first word; what users expect from chat products.
- Cons: shows interim text, which is exactly the text written alongside a tool call: a model
  that writes "your refund is on its way" while proposing a refund that goes to review has
  already told the customer. It also streams a reply before the turn has saved it, so a lost
  lease or a passed deadline leaves text on screen that the conversation doesn't contain.
- Why we didn't use it here: the product's promise is that code, not the model, decides
  refunds; streaming the model's words before the code decides breaks that on screen.
- When it WOULD be the better choice: an assistant with no write tools, or whose replies are
  long explanations (a KB answer) where time to first word dominates and nothing the text says
  can be contradicted by code afterwards.

#### Option C: Stream deltas provisionally and retract them if a tool call follows — rejected
- How it works: forward deltas marked as a draft; if the response turns out to carry a tool
  call, tell the client to remove the draft.
- Pros: word-by-word display for plain replies.
- Cons: a retraction can't unsay a promise the customer has read; providers may send text
  before the tool call, so most drafts that matter are the ones retracted.
- Why we didn't use it here: it keeps Option B's failure and adds a protocol to hide it.
- When it WOULD be the better choice: where a wrong draft is harmless (search suggestions).

#### Option D: Stream the saved reply in chunks after the code accepts it — rejected at the API
- How it works: Option A, but the reply event is split into small chunks to look like typing.
- Pros: the familiar typing effect with Option A's guarantee.
- Cons: it adds no information and delays the end of the reply; it's presentation.
- Why we didn't use it here: the UI can animate the saved reply if wanted (the UI ADR's call);
  the API shouldn't fake a stream.
- When it WOULD be the better choice: a client that can't animate (a plain terminal client).

### Part 2 — How a turn relates to the request that started it

#### Option A: The request streams its own turn; the turn runs in a task the response only reads from — CHOSEN
- How it works: `POST /conversations/{id}/messages` starts the turn (ADR-008: lease, message
  saved, C01) and runs it in an `asyncio` task that the response doesn't own. The task puts
  status and outcome events on an in-process queue; the response drains it as SSE and ends
  after the outcome. If the client disconnects, the response stops reading; the turn finishes,
  saves its outcome to `events`, and releases its lease. The outcome event carries its `events`
  id, so a reconnecting client resumes the conversation stream (`Last-Event-ID`) and sees it.
- Pros: a dropped connection never leaves a half-run turn or a held lease; one request per
  message, as ADR-003 and ADR-008 describe; status events needn't be stored (they're lost on a
  drop, which costs nothing: the outcome is stored).
- Cons: the turn and its live status live in one process; tasks still running at shutdown need
  a grace period (the lease covers a crash: it expires, and the next message may start).
- Cost/latency/complexity profile: low to medium; the task needs a strong reference and a
  shutdown wait.

#### Option B: `POST` returns 202; everything arrives on the conversation stream — rejected
- How it works: the message is accepted, the turn runs in the background, and the client reads
  status and outcome only from `GET /conversations/{id}/events`.
- Pros: one stream for everything; scales out naturally if events are pushed between processes.
- Cons: status events must be stored (rows nobody needs after the turn) or pushed between
  processes; the client must hold the stream open before posting or race the first events;
  with polling (Part 3), status arrives up to one interval late.
- Why we didn't use it here: it moves transient progress into durable storage to save a second
  connection the client already makes for a few seconds.
- When it WOULD be the better choice: several API instances behind a balancer with pub/sub
  between them, or clients (mobile) that keep one long-lived stream anyway.

#### Option C: Run the turn inside the response's generator — rejected
- How it works: the streaming response calls the turn and yields its events.
- Pros: the simplest code.
- Cons: the server cancels the generator when the client disconnects, so the turn is cancelled
  between steps: no outcome is saved, the lease stays until it expires (30 s), and the
  customer's retry gets 409 until then.
- Why we didn't use it here: a closed tab must not break a turn.
- When it WOULD be the better choice: a read-only answer where a cancelled turn loses nothing.

#### Option D: Queue the turn for the worker process — rejected
- How it works: the API enqueues; a worker (ADR-014) claims and runs the turn.
- Pros: API processes stay thin; turns survive an API restart.
- Cons: contradicts ADR-008 (turns are request-driven, under a turn lease, never claimed by
  workers); adds queue latency and a second claim system for a few seconds of work.
- Why we didn't use it here: the lease already makes a crashed turn recoverable.
- When it WOULD be the better choice: turns that take minutes (long tool chains, batch work).

### Part 3 — How the conversation stream learns of new events

After Part 2, this stream carries only what happens after a turn: a reviewer's decision, an
expiry, the refund's outcome. A delay of a second or two is invisible there.

#### Option A: Poll `events` every 2 s per open stream, bounded by the stream's lifetime — CHOSEN
- How it works: `SELECT … WHERE conversation_id = :c AND id > :last ORDER BY id`, using the
  existing `(conversation_id, id)` index, every `CHAT_STREAM_POLL_SECONDS` (2); the stream
  closes after `CHAT_STREAM_MAX_SECONDS` (ADR-003) and the client reconnects with
  `Last-Event-ID`.
- Pros: works through any connection pooler; no listener connection; correct across every
  process that writes events; catch-up and live updates are the same query.
- Cons: one query per open stream per interval, idle or not; on a serverless database, open
  streams keep the compute awake (its free allowance is the deploy ADR's to check).
- Cost/latency/complexity profile: low; latency ≤ 2 s.

#### Option B: Postgres `LISTEN/NOTIFY` — rejected for now
- How it works: writers `NOTIFY` on insert; each API process holds one `LISTEN` connection and
  wakes the matching streams.
- Pros: near-instant delivery; no idle queries.
- Cons: needs a session-mode connection per process, which a transaction-mode pooler can't
  provide (the deploy ADR must check the host's direct endpoint); a missed notification during
  a reconnect still needs a catch-up query, so polling's code stays anyway.
- Why we didn't use it here: it saves at most two seconds on events nobody is waiting on live.
- When it WOULD be the better choice: many open streams (thousands) or live collaboration, where
  idle polling costs more than a listener.

#### Option C: In-process wake-ups — rejected
- How it works: the code that appends an event wakes streams in the same process.
- Pros: instant within one process, no queries.
- Cons: the worker and the reviewer's request may be in other processes; still needs polling.
- When it WOULD be the better choice: a single process that writes every event.

#### Option D: Redis pub/sub — rejected
- Pros: the standard fan-out for many instances.
- Cons: another service and account to run on a free tier for a two-second gain.
- When it WOULD be the better choice: several instances and thousands of streams.

### Part 4 — Rate limits on a shared model budget

#### Option A: Limits in Postgres, checked when a turn starts — CHOSEN
- How it works: in the turn-start transaction, before the message is saved: per user, at most
  `CHAT_USER_MESSAGES_PER_MINUTE` and `CHAT_USER_MESSAGES_PER_DAY` (counted from
  `customer_message` events), and at most `CHAT_USER_TOKENS_PER_DAY`; across all users, model
  tokens today below the provider's demo reserve (ADR-025). Tokens come from `llm_calls`
  (every purpose: turn, warrant, summary) joined to the conversation's user; a call whose usage
  the provider didn't fully report counts its prompt and output characters as tokens (ADR-028's
  one token per byte, an over-count). Over a limit: 429 with a reason (`rate`, `daily`,
  `demo_budget`) and `Retry-After`; nothing is saved and no model is called.
  **Built this way (clarifying the text above, 2026-12-01):** the check runs inside
  `turn/start.py`'s own transaction, right after the lease is taken, before the customer's
  message is saved — not a separate pre-check in the API layer. A pre-check would be a second,
  racy round trip (check, then save, in different connections); checking under the lease that
  already serializes this conversation's writes, in the same connection, matches "before the
  message is saved" literally and keeps the check-then-act window as narrow as the code allows.
  Over any limit, the whole transaction rolls back, the lease included, so nothing about the
  attempt is written. The global ceiling needed its own setting, `CHAT_DEMO_RESERVE_TOKENS`
  (per provider): the eval harness's `EVAL_DEMO_RESERVE_TOKENS` is a budget-tool setting, read
  by nothing in production; the two numbers for the same provider are kept in sync by hand.
- Pros: one source of truth already written by every call; survives restarts and counts every
  process; the global ceiling protects every visitor from one script.
- Cons: two or three indexed queries per message; the day boundary is UTC, not the provider's.
- Cost/latency/complexity profile: low; milliseconds per message.

#### Option B: In-memory token bucket in the API process — rejected
- Pros: no queries; standard libraries exist.
- Cons: resets on every deploy; per process; counts requests, not the tokens warrant and
  summary calls spend afterwards.
- When it WOULD be the better choice: a coarse request-rate guard in front of a single process.

#### Option C: Redis (a hosted free tier) — rejected
- Pros: fast atomic counters shared by all instances.
- Cons: another account and failure point; tokens are already counted in Postgres.
- When it WOULD be the better choice: high request rates across many instances.

#### Option D: Per-IP limits at the edge (a CDN or the host's proxy) — rejected as the limit
- Pros: stops floods before they reach the app.
- Cons: knows addresses, not users or tokens; shared networks punish many users for one.
- When it WOULD be the better choice: alongside Option A against unauthenticated floods, which
  token verification already rejects cheaply here.

## Decision

**Part 1 A, Part 2 A, Part 3 A, Part 4 A.** The contract:

**Identity.** The user is the token's `sub` (ADR-003). A customer must already exist in
`customers`; the API never creates one, and a verified user without a row gets 403
`no_account`. Who the demo customers are is the deploy ADR's decision: ADR-019's single
manifest seeds both services, so its owner ids must be the demo accounts' Clerk ids, and a
customer created at sign-up would also need charges written into refund-api at runtime.

**Customer endpoints** (role `customer`):
- `POST /conversations` → 201 `{id}`; `GET /conversations` → the user's own.
  **Built this way (clarifying the text above, 2026-12-02):** each item also carries `preview`
  — the conversation's latest event (by `events.id`), projected through the same `customer_view`
  allowlist both streams already use, or `null` if nothing's been stored yet or the latest event
  isn't one the customer may see. A LATERAL join fetches it (one row per conversation, the
  existing `(conversation_id, id)` index). This is additive to the response shape, not a
  breaking change to the contract above; the UI's chat list needed something better than a bare
  id and a timestamp to show, and reusing the projection already built for the two live streams
  was simpler and safer than inventing separate preview-rendering rules.
- `POST /conversations/{id}/messages` `{text}` → an SSE stream: `status` events (transient,
  no id), then the turn's stored events with their `events` ids (its `reply`, and
  `pending_review` when a refund goes to review), then the stream ends. A message answered at
  the turn's start (a pending refund, C01) streams only its stored reply.
- `GET /conversations/{id}/events` with `Last-Event-ID` → SSE of stored events after that id:
  history on first connect, then live (Part 3), closed after its maximum lifetime.

**Reviewer endpoints** (role `reviewer`):
- `GET /reviews` → runs in `AWAIT_APPROVAL`, earliest `review_deadline` first.
- `GET /reviews/{run_id}` → the proposal (order, amount, currency), the conversation's customer
  messages, the fired rule ids with C02 pattern ids and the warrant status (never the warrant
  model's quote or other free text from the model), `review_hash`, `review_revision`, deadline.
- `POST /reviews/{run_id}/approve` `{review_hash, review_revision}` and
  `POST /reviews/{run_id}/decline` `{reason, review_revision}` → ADR-003's compare-and-set
  with ADR-009's A01–A03; 200, or 409 when the review is stale, decided or expired.
  **Built this way (clarifying the text above, 2026-12-01):** approve binds to A01 `review_hash`
  because it moves money to an exact proposal; decline's request carries no hash, by the ADR's
  own wording, and binds only to A02 (not the run's own customer) and A03 (`review_revision`) —
  nothing is lost by this, since declining sends nothing. Decline needed no new `RunStatus` or
  migration: it reuses the already-allowed `AWAIT_APPROVAL → ESCALATED` transition, with a
  fixed `escalation_reason` (`reviewer_declined`) and the reviewer's actual text filed in the
  decision log's snapshot, audit-only (ADR-009 non-disclosure). Building this surfaced a gap
  predating ADR-031: A03 was only bumped for a C01-flagged message during `AWAIT_APPROVAL`, not
  for an ordinary one, so a reviewer's loaded page could go stale without anything catching it;
  fixed as part of this slice (`turns.bump_review_revision`), not papered over.
  **Second gap, found 2026-12-02 by actually driving a decline through the real UI (not just
  checking `runs.status` at the database level):** `reviewer_decline` never wrote the customer
  a `reply` event at all. Approve doesn't need to — the run becomes `APPROVED`, which the worker
  claims and eventually turns into `refund_issued`. Decline's `ESCALATED` status is never
  claimed by anything again, so without writing the reply here, in this same transaction, the
  customer's chat would sit on "awaiting review" forever with no sign anything happened. Fixed
  by appending the `review_declined` template event (already defined in `core/replies.py`,
  already rendered by the UI — just never sent) in `reviewer_decline` itself, right after its
  decision row.

**Errors.** 401 missing or invalid token. 403 wrong role, or no customer row. **404 for a
conversation or review that doesn't exist or isn't the caller's, byte for byte the same
response** (as the order lookup, ADR-020). 409 a reply in progress (ADR-008) or a stale review.
422 an invalid message (the turn's existing length check). 429 a limit (Part 4). 503 with
`Retry-After` when the turn's start hits its lock timeout (ADR-024's Option C mapping).

**Settings, validated at startup:** `CHAT_STREAM_POLL_SECONDS` (2),
`CHAT_STREAM_MAX_SECONDS` (300), `CHAT_USER_MESSAGES_PER_MINUTE` (6),
`CHAT_USER_MESSAGES_PER_DAY` (60), `CHAT_USER_TOKENS_PER_DAY` (20,000); the global ceiling is
ADR-025's demo reserve. The defaults are unmeasured starting points.

### Tests (each with a negative control)
| Test | Negative control |
|---|---|
| A response with text and a tool call sends no text to the client; the reply event carries only saved text | Forwarding `on_text` deltas shows a planted "your refund is on its way" |
| A client that disconnects mid-turn: the turn finishes, its outcome is saved and released, and the conversation stream delivers it | Running the turn in the response generator leaves no outcome and a held lease |
| Each streamed outcome event carries its stored event's id; resuming from the last one gives no duplicate and no gap | Emitting a fresh id duplicates the outcome on resume |
| Another user's conversation or review gives the same bytes as a missing one | Returning 403 for a foreign id makes ids an oracle |
| A customer token on every reviewer endpoint gets 403 | Removing the role check approves a refund as a customer |
| A verified user without a `customers` row gets 403 and nothing is written | Creating the row on first request lets any sign-up act as a customer |
| Each limit: the message past it gets 429 with its reason, nothing is saved, no model is called | Checking after saving stores the rejected message |
| Tokens counted include warrant and summary calls and uncounted usage | Counting only `turn` calls with full usage lets a run exceed the ceiling |
| A second message during a turn gets 409; a turn-start lock timeout gets 503 with `Retry-After` | Mapping the timeout to 500 |
| A token in the query string is refused | Accepting `?token=` |
| A stream closes at its maximum lifetime and the client resumes with `Last-Event-ID` | No lifetime keeps a revoked token's stream open |

## Consequences
- New: `agent/api/` (routes, token verification, SSE), a turn callback for status and outcome
  events (no change to the turn's steps or what it saves), a limits module, settings above.
- **New dependencies** (to be approved before installing): a web framework and ASGI server
  (FastAPI and uvicorn, as refund-api uses) and a JWT library with RS256 and JWKS support.
- **Not built here, needed before deploy:** the review-expiry sweeper (ADR-003; the worker's
  job), the demo accounts and their seeding (deploy ADR), and ADR-029 S3/S3a.
- The reply appears whole, not word by word; status events carry the wait.
- Status events are lost on a dropped connection; outcomes never are.
- Limits count UTC days and include the over-count for unreported usage; a heavy demo day ends
  for everyone at the reserve, by design, with a clear 429 reason the UI can show.
- `KNOWN_TRADEOFFS.md`: no word-by-word replies; polling idle streams; limits per account, so
  shared demo accounts share them; unmeasured defaults.
- **Revisit if:** replies grow long enough that time to first word matters and no write tool
  is involved (Part 1 B for those turns); more than one API instance or many open streams (Part
  3 B or D); request floods reach the app before token verification (add Part 4 D).

## Interview-ready summary
"My agent streams progress, not the model's words. A model response can carry text and a tool
call at once, like 'I've refunded you' plus a refund proposal that the code then sends to a
person; token streaming would show that promise before the code decided, so the customer sees
step status and then the reply the code accepted. The turn runs in a task the HTTP response only
reads from, so a closed tab never cancels it halfway; the outcome is stored and the client
resumes from its event id. Later events, a reviewer's decision or the refund's result, come
through a polled event stream, because nobody waits on them live and polling works through any
pooler. And because the demo runs on a shared free model budget that about seventeen
conversations a day can exhaust, every message is checked against per-user and global token
limits counted from the same table that records every model call. Token streaming would be the
right call for a read-only assistant with long answers; Redis or LISTEN/NOTIFY when there are
many instances and thousands of streams."
