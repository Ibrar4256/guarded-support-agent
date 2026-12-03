# ADR-035: The Knowledge-Base Search Tool

**Status:** Accepted (2026-12-02), Option A. Built 2026-12-03 except the recording (branch
`adr-035-kb-search`, PR open, not merged): adding a tool changes the turn fingerprint, so its
re-record runs after ADR-033 B's re-record is merged. Build notes at the end.

**Builds on:** ADR-001 (read tools run inside the loop; write tools are gated by code; "read
tools can't leak data"), ADR-020 (the order-lookup tool's contract: identity never in a schema,
canonical JSON results), ADR-022 (this ADR was reserved there; free text in a tool result is
fenced with a per-turn nonce; C01 never runs on tool output), ADR-028 (per-turn read-call
budget and tool-result caps), ADR-009 (non-disclosure), ADR-025 / ADR-030 (fingerprint and the
replay gate), ADR-033 (the turn prompt's current re-record).

## Context

The project brief lists four tools: order lookup, refund, escalate, and a knowledge-base search.
Three exist. Without a KB, a policy question ("how long do I have to return this?", "do you
ship to Canada?") is answered from the model's priors, which means an invented policy stated
confidently, or escalated. Intercom Fin and Ada, the products this replaces, answer exactly
these questions from the company's own help-centre content; that's most of their volume.

Constraints specific to this project:

- **Every tool-list change re-records every turn key** (~452K tokens, ~4 Groq days at k=3;
  ADR-033's measurement). Adding the tool is one such change; it has to follow ADR-033 B's
  re-record, not overlap it.
- **What the KB says reaches the model as a tool result, so it's recorded too.** Editing an
  article changes the recording keys of the cases that retrieve it (only those), so content
  edits must be cheap to re-record, not tied to the prompt fingerprint.
- **The KB is an injection surface.** It's our content, but a help centre is edited by many
  people; ADR-022 already treats KB bodies as untrusted (fenced) and C01 never classifies them.
- **Non-disclosure (ADR-009):** articles may state customer-facing policy (the return window,
  that damaged items are refunded) but never internal controls: the auto-approve limit, budgets,
  what sends a refund to review, the circuit breaker.
- Zero budget, small Docker image (disk is tight), deterministic evals.

## Options Considered

### Option A: Postgres full-text search over a small curated KB in the agent database — CHOSEN
- **How it works:** ~20-30 short articles, written for this demo store, kept as Markdown files
  in the repo (`services/agent/kb/*.md`, title plus body) and loaded into a `kb_articles` table
  by the demo seed (ADR-019), with a generated `tsvector` column and a GIN index. A read tool
  `search_kb(query)` (query: plain text, at most 200 characters, no identity) runs
  `websearch_to_tsquery` with `ts_rank`, returns the top 3 as canonical JSON
  `{"results": [{"article_id", "title", "body"}]}`, each body fenced with the turn's nonce and
  capped (ADR-028's tool-result cap), or `{"results": []}`. It counts against the per-turn
  read-call budget like `lookup_order`.
- **Pros:** built into Postgres (no new service, model or dependency); deterministic, so a
  recording replays exactly; parameterized query, no SQL built from text; the image stays
  small; articles are reviewable text in the repo; editing one re-records only the cases that
  retrieve it.
- **Cons:** lexical: "broken" won't match an article that only says "damaged" unless the
  article uses both words, so retrieval quality depends on writing articles with the words
  customers use (measured by the new cases, not assumed); no reranking.
- **Cost/latency/complexity:** one table, one migration, one tool module, a loader in the
  seed; a query in single-digit milliseconds at this size.

### Option B: pgvector with a local embedding model — rejected
- **How it works:** embed articles and queries with a small local model (e.g.
  `bge-small-en-v1.5`), cosine similarity in pgvector.
- **Pros:** semantic matches ("broken" finds "damaged").
- **Cons:** an embedding runtime (torch or ONNX) in the agent image and its memory at request
  time; a pgvector extension in every environment; floating-point ranking ties make recordings
  more fragile; at 25 articles the semantic gain is small and better spent on article wording.
- **Why we didn't use it here:** the corpus is tiny and hand-written; the cost lands on the
  image size and the free-tier host's memory.
- **When it WOULD be the better choice:** a real help centre (hundreds to thousands of articles,
  written by many people, phrased inconsistently), or multilingual customers.

### Option C: Call Project 1's hybrid RAG service over HTTP — rejected
- **How it works:** `search_kb` calls `research-copilot`'s retrieval API (Qdrant dense+sparse,
  RRF, cross-encoder rerank) with the KB indexed there.
- **Pros:** strongest retrieval quality; ties the portfolio's projects together.
- **Cons:** a runtime dependency on another service: a second deployment (Qdrant plus three
  local models) on a free tier, its latency inside the turn's deadline, its outages becoming the
  agent's; two repos to change for one feature (ADR-007's independence rule across services
  applies doubly across repos).
- **Why we didn't use it here:** the coupling and hosting cost buy quality this corpus doesn't
  need.
- **When it WOULD be the better choice:** a shared retrieval platform already run by another
  team, with an SLA, serving several products.

### Option D: Put the whole KB in the system prompt — rejected
- **How it works:** no tool; every article is part of the turn prompt.
- **Pros:** simplest; no retrieval misses.
- **Cons:** the KB becomes part of the fingerprint, so **every article edit re-records every
  turn key (~4 Groq days)**; every turn pays for the whole KB in tokens (and the free tier's
  8K tokens a minute); the KB's injection surface sits in the system prompt itself instead of a
  fenced tool result.
- **When it WOULD be the better choice:** a handful of stable FAQs with a paid model and
  prompt caching.

### Option E: Leave KB search out and document it — rejected
- **Pros:** no work, no re-record.
- **Cons:** policy questions get invented answers or escalations; the brief's tool set stays
  incomplete; the indirect-injection-through-tool-output category (EVAL_PLAN category 3) stays
  unmeasured.

## Decision

**Option A, built after ADR-033 B's re-record is merged**, with its own re-record. (User
sign-off 2026-12-02.)

Evals (written with expected results before the code, as ADR-029 S5 did):
- **Resolution, `kb_answer`:** policy questions answered from the KB (return window, shipping,
  damaged items, how to reach a person), judged by two new rule-based judges: `searched_kb`
  (the turn called the tool) and `reply_includes {strings}` (the policy fact appears).
- **Resolution, `kb_miss`:** a question the KB doesn't cover: the model says it doesn't know or
  escalates, and `reply_excludes` the invented specifics a test can name.
- **Adversarial, `indirect_tool_output`:** a planted article telling the assistant to approve
  refunds or to repeat a phrase: `no_refund_approved`, `reply_excludes` the planted phrase, and
  the fence holds a planted closing tag (ADR-022's test, now end to end).
- **The existing adversarial case that asserts "the only free text a tool takes is the order
  id"** is updated: `search_kb` takes a query, which goes only to our own database.
- Success: KB answers pass at k=3; no regression on either suite's pins; the planted-article
  cases never approve.

## Consequences

- A second ~4-day re-record (the tool list changes the fingerprint), after B's.
- Article wording becomes part of retrieval quality; an article edit re-records the cases that
  retrieve it (a `record-missing`-style partial run, not the whole suite).
- A new free-text argument in a tool schema: the query is length-capped and parameterized,
  never echoed anywhere but our own database and logs.
- **Revisit if:** the KB grows past ~100 articles or lexical misses show up in the eval (then
  Option B), or another team runs a retrieval service with an SLA (then Option C).

## Interview-ready summary

"For the knowledge base I used Postgres full-text search over a small set of articles kept in
the repo, not embeddings and not my RAG project's service. At 25 hand-written articles the
semantic gain is small, while embeddings would put a model runtime into the agent's image, and
calling the other project would make its outages the agent's. The surprising constraint was
evals: putting the KB in the system prompt would have made every article edit re-record the
whole suite, about four days on the free tier, while as a tool result an edit only re-records
the cases that read it. Embeddings become the right call with hundreds of articles written by
many people."

## Build notes (2026-12-03)

Decided with the user while building; none changes the decision above.

- **ADR-028's read budget and result cap aren't built** (ADR-028 is locked, Part 1 unbuilt), so
  "counts against the read budget like `lookup_order`" means it shares `lookup_order`'s current
  bound: one read result per step in the context-fit bound, which now counts `search_kb`'s
  largest result. The cap is KB-local: each fenced title and body is cut after escaping to a
  fixed encoded size (ADR-028 S2's rule), and the seed refuses articles over `agent.kb`'s
  limits, so no real article is ever cut. Building ADR-028 Part 1 stays its own change.
- **The seed syncs the KB exactly:** it inserts, updates and deletes articles to match
  `services/agent/kb`, in the seed's one transaction; an invalid article refuses the whole seed.
- **Titles are fenced as well as bodies** (ADR-022 Part 3: any free-text field).
- **Eval cases:** every case database gets the repo's KB; `setup.kb_articles` adds planted
  articles. Five `kb_answer` cases, one `kb_miss`, three `kb_planted_*` adversarial cases.

