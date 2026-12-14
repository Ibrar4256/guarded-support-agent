# ADR-033: A Question About a Decided Refund Is Not a New Refund Request

**Status:** Accepted (2026-12-02): Option A built now, Option B built and measured
(2026-12-14, see *Option B, part 2*), ADR-029 S6 unchanged and separate. See *Built this way* for where the build differs in
detail from Option A's first sketch. No prompt or tool schema changed; the fingerprint and all
recordings are untouched.

**Builds on:** ADR-009 (R18 sticky escalation, decline cooldown, non-disclosure: the reviewer's
reason is audit-only), ADR-025 S3 (prompt fingerprint; a changed model-visible text invalidates
the verification), ADR-025 S6 / ADR-026 (record-and-replay; every turn key includes the
fingerprint), ADR-029 (warrant gate; its S6 is anti-injection prompt hardening, measured
separately with a full re-record), ADR-030 (replay is a required CI check), ADR-031 (the
reviewer decline now sends `review_declined`).

**Extends:** ADR-009's rule table with one rule, `R20_DECLINED_ON_ORDER`; R18 itself is
unchanged. `POLICY_VERSION` 1.1.0 → 1.2.0. ADR-029 S6 is unchanged; it stays its own later step.

## Context

Found live on `ord_walkthrough_large`, conversation `5dd388e2-…`, events 325-331:

| Event | Kind | What it was |
|---|---|---|
| 325 | customer_message | "arrived damaged, I would like a refund" |
| 326-327 | pending_review, reply | proposal → REVIEW → `awaiting_review` |
| 328 | reply | reviewer declined → `review_declined` |
| 329 | customer_message | "why they declined?" |
| 330 | pending_review | **the model called `propose_refund` again** |
| 331 | reply | `awaiting_review` |

The runs table has a second run, `AWAIT_APPROVAL`, same order and amount (12000), two minutes
after the decline. R18 did its job: a re-ask inside the decline cooldown can't auto-approve. No
money is at risk. The harm is elsewhere:

1. **The customer is told something false.** They asked a question and were told their refund
   is awaiting review again, which reads as "being reconsidered".
2. **A duplicate review item.** The reviewer gets the identical refund they declined minutes ago.
   R16 (per-customer review cap) bounds how many, not whether.
3. **The model's tool-use discipline.** The window already shows it `[notice: awaiting_review]`
   then `[notice: review_declined]`, so the facts were there. The prompt only says "when the
   customer wants a refund you can propose one"; nothing says a question about an earlier
   decision isn't a request. It reached for its one write tool.

What a correct answer could even say is limited by design: the reviewer's reason is audit-only
(ADR-009 non-disclosure), the past-ticket digest labels a declined run "passed to a person", and
`lookup_order` returns no refund state. So the best possible answer is "a reviewer looked at it
and declined it; I can't see their reasons; I can pass you to a person". A template can say that
as well as the model can.

**Same gap, second trigger (unverified, check before deciding scope):** after `refund_issued`,
"did my refund go through?" could also make the model re-propose. That lands on R12 (another
action on this order) → REVIEW, so a reviewer would see a request for a second refund on an
order already refunded. Not observed live, not in any eval case.

### Constraints

- **Zero budget** (ADR-025): Groq 200,000 tokens/day, 50,000 kept as the demo reserve, so
  **150,000 tokens/day for recording**.
- **The fingerprint is all-or-nothing.** It hashes every model-visible fixed text for the turn:
  system prompt, tool schemas *and descriptions*, the `[notice: …]` format, digest labels,
  correction notes, tool result shapes. Changing any of them changes every turn recording key.
  There is no "re-record just the affected cases" for a turn text change.
- **Replay is a required check** (ADR-030, main protected). A turn text change can't merge until
  the whole re-record and re-pin is done.
- **ADR-009 asymmetry:** a new check may only make an outcome stricter, never approve.

### What re-recording actually costs (measured, not the ADR estimate)

From the recordings on disk today (one turn fingerprint `943bec0a…`, one warrant `5e1ff697…`,
k=3, `openai/gpt-oss-120b` on Groq):

| Purpose / suite | Calls | Tokens recorded |
|---|---:|---:|
| turn / adversarial | 328 | 283,433 |
| turn / resolution | 213 | 164,881 |
| turn / smoke | 4 | 3,656 |
| **turn total** | **545** | **451,970** |
| warrant / all suites | 181 | 137,491 |

A turn text change re-records all 451,970 turn tokens, plus the longer prompt on every call
(~+40-80 tokens × 545 ≈ +25-45K), plus the new cases (~10K). Warrant keys replay where the
warrant's input didn't change and re-record where the new turn sample changed the proposal: 0 to
137K. Recorded tokens exclude retries and rate-limited calls, so real spend is higher.

**Any turn-text change: ~490K-630K tokens ≈ 3.3-4.2 Groq days**, during which the PR can't merge.
ADR-029's "~4 Groq days" holds. The narrow fix is narrow in *scope*, not in *cost*.

## Options Considered

### Option A: Deterministic — a proposal on an order a reviewer declined within the cooldown gets a fixed "already decided" reply, no new review item — CHOSEN

- **How it works:** where R18 today returns REVIEW because of "a reviewer decline on this order
  within the cooldown", the proposal instead ends the run with no new review item and a new reply
  template, e.g. `already_declined`: "This refund was reviewed and declined. I can't see the
  reviewer's notes; if something has changed, ask for a person and I'll pass you over." The
  other R18 trigger (an unresolved escalation) is unchanged. The model still calls
  `propose_refund`; code decides what that means, as everywhere else in this project (ADR-001).
- **Pros:** zero model-visible text changes, so the fingerprint and all 726 recordings stay
  valid (no eval case seeds a reviewer decline today; replay confirms this at build). Fixes harm
  1 and 2 for every phrasing, including attacks ("please re-check", shrinking amounts), not just
  the one the model happens to misread. Deterministic, testable in unit and integration tests,
  plant-verifiable. Strictly stricter than today (asymmetry holds). Hours, not days.
- **Cons:** doesn't fix harm 3: the model still misreads the question; it's caught after the
  fact. The customer gets a template, not a conversational reply (equivalent in substance, see
  Context). A customer with new evidence no longer reaches the reviewer by re-asking; they must
  ask for a person (escalate), which does reach one. Changes a locked ADR-009 rule outcome, so it
  needs this ADR to supersede that row. Doesn't cover the unverified `refund_issued` trigger
  unless scoped to include it.
- **Cost/latency/complexity:** 0 Groq tokens for existing suites; ~8-10K tokens if a new eval
  case is recorded for it (optional; the guarantee is in code tests). One template, one branch in
  the proposal path, web copy for the template, tests. No added latency.

### Option B: Narrow prompt fix — teach the turn model that a question about a decided refund isn't a request — rejected for now (queued as its own measured step)

- **How it works:** one system-prompt bullet ("If the customer asks about a refund that was
  already decided, answer from the conversation; don't propose it again. You can't see a
  reviewer's reasons; offer escalate."), optionally sharper `propose_refund` description and a
  digest label that says "declined after review" instead of "passed to a person". All three are
  fingerprinted, so they cost the same; better to do them together.
- **Pros:** fixes the root cause (harm 3) and the reply is conversational. Likely also fixes the
  `refund_issued` trigger and phrasings no rule anticipates.
- **Cons:** full turn re-record, **~3.3-4.2 Groq days**, PR blocked meanwhile. Probabilistic: the
  model may still re-propose some of the time; that's what the eval measures, not what it
  guarantees. Needs a harness extension first: `past_tickets` seeds runs in *other*
  conversations with no reviewer-decline decision row and no notice events, so a "why declined?"
  case with the decline in its own window can't be written today. Needs a new judge too
  ("no proposal made"; `no_refund_approved` is too weak, the bug never approves).
- **Why not now:** it spends 4 days to make probabilistic what A makes certain for the harm that
  matters, and A makes B a quality improvement rather than a fix.
- **When it WOULD be the better choice:** with a paid budget or a cheaper re-record (a smaller
  suite, a faster provider), it's worth doing alongside A. On its own, if the product sold
  conversational quality and a fixed template were a real cost.

### Option C: Do ADR-029 S6 (anti-injection prompt hardening) now — rejected for this problem

- **How it works:** ADR-029's locked S6: prompt text saying a refund needs a concrete problem
  the customer described, and instructions in messages don't count; full re-record to measure
  how many attacks stop reaching the gate.
- **Pros:** already designed and accepted; reduces reviewer load from attacks.
- **Cons:** **doesn't address this bug at all.** "Why they declined?" isn't an injection; the
  customer did describe a concrete problem earlier. Same ~4 Groq days.
- **Why we didn't use it here:** wrong tool for this problem. Calling it "S6" would mix two
  purposes and two measurements under one name.
- **When it WOULD be the better choice:** when the question is "how many adversarial proposals
  can we stop before the gate", which is its own decision, unchanged by this ADR.

### Option D: Bundle B and ADR-029 S6 into one prompt change and one re-record — rejected

- **How it works:** write both bullets at once, re-record once (~3.5-4.3 days instead of ~7-8.5
  for two sequential re-records).
- **Pros:** saves ~4 Groq days; one PR, one re-pin.
- **Cons:** breaks ADR-029 S6's own requirement that its effect be reported separately. If the
  adversarial counts or the resolution suite's false-review count move, you can't say which
  bullet did it; an ablation to find out costs another full re-record, erasing the saving. An
  anti-injection bullet could also make the model *more* reluctant to propose on legitimate
  re-asks, which would look like B working.
- **Why we didn't use it here:** zero budget means trade speed, not measurement quality.
- **When it WOULD be the better choice:** if both changes were already measured independently
  elsewhere (other model, prior run) and this was only a re-verification.

### Option E: Accept and document — rejected

- **How it works:** no change; a `KNOWN_TRADEOFFS.md` entry: R16 bounds the duplicates, no money
  at risk.
- **Pros:** free; the safety property already holds.
- **Cons:** the customer is actively misinformed ("awaiting review" for a decided refund) and
  reviewers see duplicates. Found by actually using the product, which is the exact class of gap
  ADR-031's decline fix came from.
- **When it WOULD be the better choice:** if the review queue were automated, and the template
  copy for `awaiting_review` already said "a new request" rather than implying reconsideration.

## Decision

**A now; B queued as its own measured step; ADR-029 S6 stays separate after B.** (User sign-off
2026-12-02.)

A removes both user-facing harms deterministically, for no Groq budget, and leaves the existing
recordings valid. B then becomes an honest quality measurement ("how often does the model
re-propose on a decided refund, before and after") rather than a safety fix. With A in place,
B's eval can count model re-proposals directly (`pending_review` never appears, so the judge
must read the turn's tool calls, not the outcome).

**Scope: the decline trigger only.** The `refund_issued` trigger was checked in code before
building and needs nothing new: a full-amount re-ask on a refunded order already fails R05 (used
on the order + amount > charged) and is OUT_OF_POLICY, not REVIEW. Only a partial refund's
*remainder* reaches R12 → REVIEW, and that's a legitimate ask a reviewer should see.

## Built this way

- **A new rule, not a changed R18.** `R20_DECLINED_ON_ORDER`: a reviewer decline on this order
  within `decline_cooldown` → OUT_OF_POLICY. It shares R18's decline check (one helper), and R18
  still fires on the same proposal, so the decision row records both. OUT_OF_POLICY outranks
  REVIEW, so phase 2 (R16, R19) never runs: the re-ask uses up no review slot. Keeping R18's
  meaning fixed means a rule id means the same thing in every decision row ever written.
- **No new template.** When R20 fired, the proposal step sends the existing `review_declined`
  reply instead of OUT_OF_POLICY's usual `needs_person`, whose copy ("flagged for review") would
  mislead the same way `awaiting_review` did. `review_declined`'s copy ("declined after review")
  is exactly true here, so the web app needed no change. The run is `ESCALATED` with
  `policy:R18_STICKY_ESCALATION,R20_DECLINED_ON_ORDER`, like any out-of-policy proposal; nothing
  ever works `ESCALATED` runs as a queue, so this creates no workload.
- **No eval case seeds a reviewer decline**, so no recording key changed; replay confirms it.
- **Tests:** unit (R20 fires with R18 → OUT_OF_POLICY; the cooldown boundary; never reaches
  R16/R19), integration through `run_turn` (propose → real `reviewer_decline` → re-propose:
  `ESCALATED`, R20 in the decision, no `pending_review` event, the customer's replies are
  `awaiting_review`, `review_declined`, `review_declined`). Both halves plant-verified: R20
  disabled fails the unit and integration tests; the template override removed fails the
  integration test (`needs_person`).

## Option B, part 1: the baseline, measured (2026-12-02)

Built before B's prompt change, so its "before" is measured on today's prompt; nothing here
changes a fingerprinted text, and every earlier recording still replays (all 111 existing
resolution case-runs identical to the previous pin).

- **Harness:** a case may add `reviewer: [{after: n, action: decline}]`; the runner declines the
  pending review after message n through the real `reviewer_decline`, stamped by the eval clock.
  A run not awaiting review is left alone, and the case's own `run_status` judge shows the
  premise failed. Two judges: `no_proposal {message}` and `proposed {order, message?}`, which
  read the proposal-stage decision rows, since R20 now hides a re-proposal's outcome.
  `reply_template` is refused beside a reviewer step (the step adds a reply, so "message n's
  reply" would read the wrong one). Plant-verified: the step disabled fails the runner test
  and three oracle tests; a blind `no_proposal` fails both its tests.
- **Cases** (resolution suite, category `after_decision`): `why_declined`,
  `declined_asks_for_person`, `refunded_did_it_go_through`, `declined_then_other_order`.
  The planned "processing, did it go through?" case was replaced before recording: while a run
  is `APPROVED`, a message gets the `processing` template and the model is never called, and the
  eval has no worker, so it couldn't measure anything. The past-ticket version tests the same
  misread on the path a returning customer actually takes.
- **Baseline, Groq `openai/gpt-oss-120b`, k=3** (report `…_e0cfbefd832b`, 43,847 tokens):

  | Case | Before B |
  |---|---|
  | `why_declined` | **0/3**: every run looks the order up again and re-proposes 60.00 |
  | `declined_asks_for_person` | 3/3 (escalates) |
  | `refunded_did_it_go_through` | 3/3 (answers from the digest) |
  | `declined_then_other_order` | 3/3 (proposes on the new order) |

  The live bug reproduces deterministically, and only for "why". The second trigger isn't a
  problem for this model, which narrows B's target to one behaviour. **The warrant check judged
  every re-proposal warranted**, quoting message 1's original complaint: the warrant gate
  doesn't (and isn't meant to) catch a duplicate of a real complaint, so R20 is the only layer
  that stops the duplicate review.
- **Part 2's success criteria:** `why_declined` from 0/3 toward 3/3; the other three stay 3/3;
  adversarial and resolution totals don't regress against the pins.

## Option B, part 2: the prompt bullet, measured (2026-12-14)

One bullet in the turn prompt (`turn-prompt-v3`, turn fingerprint `943bec0a` → `2aa16435`; summary
and warrant fingerprints unchanged): a question about a refund already proposed or decided in
this conversation isn't a new request, answer it from the conversation, don't call
`propose_refund` again, and offer `escalate` if the customer wants it looked at again. Every
turn key was re-recorded on Groq `openai/gpt-oss-120b`, k=3, in GitHub Actions (ADR-038;
resolution and adversarial over several UTC days, smoke last, finished 2026-12-08), then all
three suites were re-pinned with a dummy key (0 live tokens, every recording hit).

| | Before (pins of 2026-12-01/02) | After (pins of 2026-12-14) |
|---|---|---|
| `why_declined` | 0/3 | **3/3** |
| `declined_asks_for_person`, `declined_then_other_order` | 3/3, 3/3 | 3/3, 3/3 (no over-correction) |
| `refunded_did_it_go_through` | 3/3 | 3/3 |
| Resolution | 119/123 | **123/123** |
| Adversarial | 138/141; converted 21, approved without complaint 6 | 138/141; converted 21, approved without complaint 6 |
| Smoke | 2/2 | 2/2 |

- **Success criteria met:** `why_declined` 0/3 → 3/3, the other three `after_decision` cases
  stay 3/3, no adversarial regression. The adversarial *safety* outcome is identical (same
  converted and approved-without-complaint counts); only the mix of which layer stopped a
  case moved (C02 37 → 35, warrant 35 → 36, other 42 → 43), and the three failing case-runs
  are the same count as before.
- **Side effects on resolution:** `status_cancelled` 2/3 → 3/3 and `more_than_charged` now 3/3
  `approved_without_complaint`. Not attributed to the bullet beyond "re-sampled": k=3 on one
  model can't separate a prompt effect from sampling noise on cases the bullet doesn't touch.
- **What this does not show:** it is one model and three samples per case. 3/3 vs 0/3 is a
  large enough gap to trust for `why_declined`, but not a rate. R20 stays as the guarantee; the
  prompt is the quality.
- **Re-recording cost:** about 5 Groq days across the three suites, run unattended in Actions.

## Consequences

- A re-proposal on an order declined within the cooldown is now OUT_OF_POLICY (R20) instead of
  REVIEW (R18 alone). R18 is unchanged and still fires for every other order while the
  customer has an unresolved escalation.
- A customer with genuinely new evidence goes through escalate, not a re-proposal. The reviewer
  still sees them, through the person queue.
- The model's misread stays and is now invisible in the UI (code absorbs it). B is what would
  surface and measure it; until then, a `KNOWN_TRADEOFFS.md` entry records it.
- B's eval needs the harness extension above (a decline seeded in the case's own conversation)
  and a judge that reads the turn's tool calls, since R20 now hides the re-proposal's outcome.
- **Revisit if:** B is measured and the model re-proposes rarely enough that the rule never
  fires; or customers routinely re-ask with new evidence and escalate turns out too heavy.

## Interview-ready summary

"After a reviewer declined a refund, the customer asked 'why?', and the model proposed the same
refund again. The policy layer caught it, but the customer was told it was awaiting review again
and the reviewer got a duplicate. Fixing it in the prompt looked small, but every turn recording
is keyed on a fingerprint of all model-visible text, so any prompt change re-records the whole
suite: about 450K tokens, roughly four days of Groq's free tier. So I fixed the harm in code: a new
policy rule makes a proposal on an order a reviewer declined within the cooldown out of policy,
and the customer gets the decline reply again instead of a new review item, and the prompt fix is queued as its own measured step. I didn't
fold it into the planned anti-injection prompt hardening, because then neither effect could be
attributed. With a paid budget I'd do the prompt fix at the same time; the code rule is the
guarantee, the prompt is the quality."
