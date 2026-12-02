# ADR-034: Resolving Escalations — Building ADR-009's Missing Reviewer Action

**Status:** Accepted (2026-12-02), Option A. Built (see *Built this way*).

**Builds on:** ADR-009 (R18 sticky escalation; "a reviewer can resolve any run with
`escalated_at` or `c01_flagged_at` set (`escalation_resolved_at`, `escalation_resolved_by`;
logged). Until then, R18 sends that customer's new proposals to review"; reviewer-originated
refunds out of scope for v1), ADR-003 (reviewer role claim), ADR-031 (reviewer endpoints:
queue, detail, approve, decline), ADR-032 (reviewer UI), ADR-033 (R20).

## Context

ADR-009 specified the resolve action, and migration 0001 created both columns and the
`escalation_resolution` decision stage, but no code path
ever sets `escalation_resolved_at`. ADR-031 built approve and decline and stopped there. The
consequence is permanent:

- **Every customer who has ever been escalated is sticky forever.** R18 sends all their future
  proposals, on any order, to review. Escalation reasons include ordinary ones: the customer
  asking for a person (`escalate_tool:customer_requested_person`), a C01 flag on abusive
  language, a model step budget, any out-of-policy proposal, and every reviewer decline.
- **The demo customer is already in this state:** after the walkthrough's decline, every refund
  the demo customer asks for goes to review, so the auto-approve path can't be shown again
  without resetting the database.
- **"A person will follow up" is a promise nothing tracks.** There's no list of open
  escalations; a reviewer sees only `AWAIT_APPROVAL` runs.

The stickiness itself is right and stays (ADR-009's cascade: without it, a calm re-ask could
auto-approve while a human is also handling the escalation, and the customer could be paid
twice). What's missing is the human step that ends it.

Constraints: no new run status or transition (ADR-008); ADR-009 asymmetry (resolving only
ends a stickiness a human placed under review; it approves nothing); non-disclosure (customers
never see reasons or rule ids); reviewer-originated refunds stay out of scope; zero budget (no
model calls); no prompt change (keeps every eval recording valid).

## Options Considered

### Option A: Build ADR-009's resolve action as written: an escalations queue and an explicit, logged resolve — CHOSEN
- **How it works:**
  - `GET /escalations` (reviewer role): unresolved runs with `escalated_at` or `c01_flagged_at`
    set, oldest first, with customer, reason code, order and amount if any.
  - `POST /escalations/{run_id}/resolve` with a required reviewer note: one conditional update
    (`escalation_resolved_at IS NULL`, the run escalated or flagged, and not in flight:
    not `AWAIT_APPROVAL`, `APPROVED` or `EXECUTING`), setting `escalation_resolved_at` and
    `escalation_resolved_by`, plus a decision row (stage `escalation_resolution`, already allowed by
    `ck_decisions_known_stage`; the note
    audit-only, like a decline's reason). Already resolved, missing or in flight answers 404,
    as ADR-031's reviews do.
  - A reviewer "Escalations" page beside the review queue, with a Resolve dialog.
  - The customer is sent nothing: resolution records that a person handled it out of band
    (ADR-009 v1). R18 stops firing for that customer once *all* their escalations are
    resolved; R20 (ADR-033) still blocks re-proposing a recently declined order.
- **Pros:** exactly the locked design, so no ADR is superseded; a human ends every
  stickiness; full audit; the promise "a person will follow up" becomes a visible queue; no
  migration, no prompt change, no tokens.
- **Cons:** a reviewer must resolve each escalation, including a decline they just made (two
  clicks for one decision); every escalation reason lands in one queue, so it can grow.
- **Cost/latency/complexity:** two endpoints, one DB function, one page; same test patterns as
  ADR-031's approve and decline.

### Option B: A, plus a reviewer decline resolves its own escalation — rejected
- **How it works:** `reviewer_decline` also sets `escalation_resolved_at` and `_by` to the
  declining reviewer, in the same transaction.
- **Pros:** saves the second click; a decline is already a human decision.
- **Cons:** a decline is often the reviewer judging the claim unwarranted, which is exactly when
  stickiness should hold on the customer's other orders. R20 covers only the same order.
  `reviewer_decline` documents "a person follows up", which this would contradict.
- **When it WOULD be the better choice:** if reviewer load were the bottleneck and declines
  were mostly honest mistakes, not suspicious claims; then as a per-decline checkbox, not a
  default.

### Option C: Stickiness expires on its own after N days — rejected
- **How it works:** R18 ignores escalations older than a configurable window.
- **Pros:** no queue labour; the demo customer recovers by itself.
- **Cons:** relaxes a safety control with no human decision, against ADR-009's "until a human
  resolves the escalation"; an abuser just waits it out; ADR-009's double-payment scenario
  returns once the window passes while a person is still handling the case out of band.
- **When it WOULD be the better choice:** as a backstop in a large operation where an
  unattended queue is the bigger risk, paired with an alert, never as the only path.

### Option D: Leave it, document it — rejected
- **Pros:** free.
- **Cons:** permanent stickiness for every customer ever escalated; the demo can't show
  auto-approval twice; a locked ADR stays half-built.

## Decision

**Option A** (user sign-off 2026-12-02). One detail settled with it: resolvable runs exclude in-flight states, so a
C01-flagged run still awaiting review is handled through approve/decline first, never resolved
from under a reviewer's open page.

## Built this way

- `db/escalation_queue.py`: `list_open_escalations` and `resolve_escalation`, one predicate for
  both (unresolved; escalated or C01-flagged; `ESCALATED` or `COMPLETED`, so never in flight:
  not `AWAIT_APPROVAL`, `APPROVED`, `EXECUTING` or `NEEDS_RECONCILIATION`). The resolve is one
  conditional `UPDATE … RETURNING` plus a decision row (stage `escalation_resolution`, outcome
  `RESOLVED`, the note in `input_snapshot`, `action_id` null when the run never proposed), in
  one transaction on the database clock. `insert_decision` now accepts a null `action_id`.
- No customer lock: a proposal evaluated concurrently reads the escalation as unresolved and
  goes to review, the safe direction.
- `GET /escalations` and `POST /escalations/{run_id}/resolve` (reviewer role; `note` required,
  422 when empty; missing, already resolved, never escalated and in flight all answer the same
  404).
- Web: an Escalations page in the reviewer console (header nav) with a Resolve dialog that
  requires a note.
- Tests: the queue's membership both ways (including in-flight and reconciling runs), resolve
  once with its audit row, refusals, the endpoints (roles, 404 bytes, 422), and the safety effect
  through a real turn: an escalated customer's proposal goes to review (R18), and after the
  resolve the same kind of proposal auto-approves. Plant-verified: allowing in-flight runs fails
  two tests; a resolve that doesn't set `escalation_resolved_at` fails the R18 test.

## Consequences

- Reviewers get a second queue. A fresh database starts with it empty; the dev database
  will show the walkthrough's escalations.
- Resolving is bookkeeping plus release: it tells the customer nothing and refunds nothing.
  A resolved customer's next proposal is judged like anyone else's (R20 still applies).
- **Revisit if:** the escalations queue grows faster than reviewers clear it (then Option C as
  an alerting backstop), or reviewer-originated refunds come into scope (v2).

## Interview-ready summary

"The policy kept any escalated customer in review until a human resolved the escalation, which
is right: it stops a calm re-ask from auto-approving while someone is handling the case. But
the resolve action was specified and never built, so every escalated customer stayed in review
forever. I built it as designed, an escalations queue and a logged resolve, rather than letting
the flag expire by time, because a time limit relaxes a safety control with no human decision
and an abuser can wait it out. I also didn't make a decline resolve itself, because a decline
is usually exactly when you want the customer to stay under review."
