# ADR-032: The Chat UI — How the Customer and Reviewer Screens Load and Stay Live

**Status:** Accepted (2026-12-01), all four recommendations as proposed. Not built.

**Locked 2026-12-01.** No further revisions; issues found from here on are fixed in code
and tests, or recorded in a new ADR that supersedes this one.

**Builds on:** ADR-007 (`web/` is a Next.js + TypeScript app, independent of the two Python
services, no shared package), ADR-003 (Clerk; the role claim; `fetch`-based SSE with a Bearer
header, since `EventSource` can't send one; streams have a maximum lifetime and reconnect with
`Last-Event-ID`), ADR-031 (the exact endpoints and events: `POST /conversations/{id}/messages`
streams status then stored events and ends; `GET /conversations/{id}/events` is the resumable
catch-up/live stream; the reviewer endpoints; 404 identical for missing/foreign ids; 429 with a
reason and `Retry-After`; 409 for a stale review or a reply in progress). It decides only what
those leave open: how pages load, how the two live channels are kept in sync with the UI, how
the screens are styled, and whether the customer and reviewer screens are one app or two.

## Context

No frontend code exists yet (`web/` is reserved, not created). The chat API is fully built and
merged. Two screens are needed: the customer's chat, and the reviewer's queue. Both consume the
same two kinds of live data — a turn's own SSE stream (a few seconds, ends on outcome) and a
conversation's resumable event stream (polled server-side, Part 3 of ADR-031) — plus ordinary
reads (conversation list, review queue, review detail) that don't change on their own.

Constraints: one developer; a public demo link; free tiers only; the safety model doesn't
depend on the frontend (ADR-003: "the Next.js frontend is a client of the API, not a security
boundary") — nothing decided here can be a safety decision, only a UX one.

## Options Considered

### Part 1 — How pages load data

#### Option A: Server Components fetch cold data; Client Components own the two live channels — CHOSEN
- How it works: a page (conversation list, review queue, a conversation's history, a review's
  detail) is a Server Component that reads Clerk's server-side session and calls the API
  directly during render. It hands that initial payload as props to a Client Component, which
  opens the turn stream and/or the event stream and merges incoming events into the same shape
  the server already rendered.
- Pros: no spinner for a list that isn't live yet; the server request reuses Clerk's
  server-side token helper, so the Bearer token for that first call never touches client JS;
  one clear line between "what loaded cold" and "what updates live."
- Cons: two fetch paths (server component, client hook) must agree on the same response shape;
  the merge point (seed from props, then append from the stream) is a piece of code that has to
  exist and be tested, same as ADR-031's own `Last-Event-ID` catch-up/live split.
- Cost/latency/complexity profile: medium; one shared type per screen, one merge hook.

#### Option B: Fully client-rendered pages — rejected
- How it works: every page is a Client Component; on mount, it calls the API with the token
  Clerk's client hook provides, then opens the streams.
- Pros: one code path; no server/client shape to keep in sync.
- Cons: every page shows a loading state before its first paint, even the ones that will sit
  there unchanged (a review's fired rule ids, a conversation's past messages); gets none of the
  App Router's server-rendering benefit beyond routing.
- When it WOULD be the better choice: a dashboard-style app where every screen is live from the
  moment it opens, so a server-fetched "cold" version buys nothing.

#### Option C: A client query library fetches everything, RSC unused for data — rejected
- How it works: Server Components only route; every fetch, including the ones that don't
  change, goes through the Part 2 query library on the client.
- Pros: exactly one fetching abstraction to learn and debug.
- Cons: gives up the free zero-JS initial render for data that's often already stable by the
  time the page is requested (yesterday's reviews, a closed conversation).
- When it WOULD be the better choice: a page whose "cold" and "live" data are the same query
  anyway, so there's no split worth keeping.

### Part 2 — Client-side sync for the two live channels

#### Option A: TanStack Query, with stream hooks pushing into its cache — CHOSEN
- How it works: each live channel is a small hook (one for the turn stream, one for the
  resumable event stream) that parses SSE and calls `queryClient.setQueryData` on the matching
  query key, instead of fetching on an interval. Reads (conversation list, review queue) are
  ordinary queries seeded with the Server Component's payload as `initialData`.
- Pros: the caching, retry and dedup work ADR-031's own API already assumes a client will do
  (don't miss `Last-Event-ID`, don't duplicate an outcome on resume) has one well-tested place
  to live instead of being hand-written per screen; the imperative cache-push API is built for
  exactly "a server push arrived, merge it into what's cached," which is this app's main pattern
  in both the chat and the review queue; devtools make a stuck stream visible while building.
- Cons: one more dependency (~13 kB gzipped); the project's state lives partly in its cache, so
  a reader has to know TanStack Query's model, not just React's.
- Cost/latency/complexity profile: low; the stream-parsing code is the same size either way, the
  library only owns where results land.

**Built this way (clarifying the text above, 2026-12-01):** the two hooks share a transport
module (`lib/sse.ts`, a hand-rolled `fetch()` + `ReadableStream` SSE-frame parser — neither
endpoint can use `EventSource`, confirmed in the built code: `GET /events` takes
`Last-Event-ID` as a header, and every call needs `Authorization: Bearer <token>`) and a
cache-merge module (`lib/conversation-cache.ts`, one `appendConversationEvent` that dedupes a
durable event by its `events` id). This was chosen over each hook parsing and merging on its
own (viable, but risks the two streams disagreeing on how to merge the same event id — they
can both deliver the same `reply`/`pending_review`, since the turn stream delivers it live and
the resumed event stream later catches up past the same point) and over also pushing the
turn's transient `status` into the query cache (rejected: status isn't server state, it's one
open connection's progress with a single reader today, the composer). A customer's own message
is never echoed by the turn stream (`OUTCOME_KINDS` excludes `customer_message`), so the
composer renders it as an optimistic placeholder (a negative id) that
`appendConversationEvent` replaces, text-matched, once the real one arrives from the event
stream. A 503 `try_again` (a lock timeout before the turn's start transaction commits, so
nothing was saved) is retried once automatically after its `Retry-After`; every other failure
surfaces to the customer and is never retried, since re-posting would create a second message.

#### Option B: Hand-rolled hooks and React state — rejected
- How it works: `useState`/`useReducer` per screen; a `useEffect` opens each stream and
  dispatches into it directly.
- Pros: zero new dependency; nothing to learn beyond React itself.
- Cons: reconnect-with-`Last-Event-ID`, de-duplicating a resumed outcome, and race-proofing two
  streams updating the same conversation all become hand-written per screen instead of once;
  this project's own rule is to "always handle edge cases... async failures," and this is
  exactly the kind of state that's easy to get subtly wrong under a flaky connection.
- When it WOULD be the better choice: a single screen with one data source and no replay/resume
  semantics to get right.

#### Option C: SWR — rejected
- How it works: Vercel's own `useSWR`/`mutate`, revalidating on an interval or on demand.
- Pros: smaller than TanStack Query; idiomatic in a Next.js app; a `mutate` call can push new
  data into a key.
- Cons: `mutate`'s API is built around "refetch or replace," not around appending one new event
  into an existing cached list, which is the shape of both the chat transcript and the review
  queue; doable, but against the grain where TanStack Query's cache API is a closer fit.
- When it WOULD be the better choice: pages that are plain polling GETs with no manual cache
  surgery — most of a typical CRUD app, just not this one's two append-only streams.

### Part 3 — Styling and components

#### Option A: Tailwind CSS + shadcn/ui — CHOSEN
- How it works: Tailwind utility classes for layout and spacing; shadcn/ui's primitives
  (button, dialog, badge, table, toast) are generated into the repo as plain, editable
  components, not installed as a compiled dependency.
- Pros: fast to get a consistent look across the many small states this UI actually has (a
  status badge per `processing`/`awaiting_review`/`escalated`/`try_again`; an accessible
  confirm dialog for approve/decline; a 429's `Retry-After` banner); owning the component
  source means no fighting a library's theme to make the chat bubbles and the reviewer table
  look like one product.
- Cons: Tailwind's class-heavy markup reads noisier in a diff than semantic CSS; shadcn adds
  its generated component files to the repo to keep current by hand.
- Cost/latency/complexity profile: low; a one-time `shadcn init` and `add` per component used.

#### Option B: Plain CSS (modules or vanilla) — rejected
- Pros: zero dependencies, smallest possible bundle.
- Cons: the approval dialog alone needs focus trapping and keyboard handling that's easy to get
  wrong by hand; every status badge and the streaming-progress indicator would be built from
  scratch with no accessibility primitives to start from.
- When it WOULD be the better choice: a single, mostly-static page where visual states are few.

#### Option C: A full component library (MUI, Chakra, Mantine) — rejected
- Pros: most components (dialog, table, toast, badge) ship ready-made.
- Cons: a heavier bundle for a two-screen demo; the library's own theme and spacing rules fight
  a from-scratch chat-bubble look; swapping it out later means rewriting every screen, not
  editing files already in the repo.
- When it WOULD be the better choice: an internal tool with many screens where visual
  consistency across a large surface matters more than a distinct look.

### Part 4 — One app, or two

#### Option A: One Next.js app, two role-gated route groups — CHOSEN
- How it works: `web/` has `app/(customer)/chat/...` and `app/(reviewer)/review/...`. Clerk's
  Next.js middleware reads the role claim (ADR-003) and redirects a customer away from
  `/review` and a reviewer away from `/chat` before the page renders.
- Pros: one deploy, one Clerk app configuration, one `fetch`/stream/token layer and one set of
  status-badge components shared by both roles; matches ADR-007's single `web/` app already
  decided for the repo.
- Cons: the bundle contains both roles' routes, though the App Router already code-splits by
  route so a customer never downloads the reviewer screen's JS; the middleware redirect is a
  second place role-gating logic exists, but it only ever improves UX — FastAPI refuses the
  wrong role on every request regardless (ADR-003), so a bug here can misroute a screen, never
  grant an action.
- Cost/latency/complexity profile: low.

#### Option B: Two separate apps/deployments — rejected
- How it works: a customer-facing chat app and a separate internal reviewer console, each its
  own Next.js project and deploy.
- Pros: the cleanest separation; the reviewer console could sit behind its own network
  boundary or auth config entirely.
- Cons: two hosting deployments and (likely) two Clerk configurations to keep in sync; the
  token/stream/status-badge code either gets duplicated or extracted into a shared package,
  which is the exact "shared code undoes the boundary" problem ADR-007 rejected Option B over
  for the two Python services.
- When it WOULD be the better choice: the reviewer console must run on a restricted network a
  public demo link can't reach, or be owned by a different team.

#### Option C: One app, client-side-only role check — rejected
- How it works: every route renders for every role; a client component checks the claim after
  mount and redirects or shows nothing.
- Pros: no middleware to write.
- Cons: a customer's browser briefly renders (or at least requests the JS for) the reviewer
  screen before the redirect fires; strictly worse than Option A for the same amount of code,
  since the middleware check is a few lines against a claim already in the verified token.
- When it WOULD be the better choice: never, given Option A costs the same to write.

## Decision

**Part 1 A, Part 2 A, Part 3 A, Part 4 A.**

**Layout** (`web/`, per ADR-007):
```
web/
  middleware.ts            # Clerk; role-based redirect between (customer) and (reviewer)
  app/
    (customer)/
      chat/
        page.tsx            # conversation list — Server Component
        [id]/page.tsx        # one conversation — Server Component + client transcript
    (reviewer)/
      review/
        page.tsx             # GET /reviews — Server Component
        [runId]/page.tsx      # GET /reviews/{run_id} + approve/decline — Server Component
                               #   + client detail/action panel
  components/
    status-badge.tsx          # processing | awaiting_review | escalated | try_again | rephrase
    chat/                     # message bubble, composer, streaming indicator
    review/                   # proposal card, approve/decline dialog (shadcn Dialog)
    ui/                       # shadcn-generated primitives (button, dialog, badge, table, toast)
  lib/
    api.ts                    # typed fetch wrapper; attaches the Clerk Bearer token
    use-turn-stream.ts         # POST .../messages → parses status/stored SSE events
    use-event-stream.ts         # GET .../events with Last-Event-ID → TanStack cache pushes
    query-client.ts             # the TanStack QueryClient instance + query keys
```

**Data flow per screen:**
- Conversation list / review queue: Server Component calls the API once, renders the list,
  passes it as `initialData` to a TanStack Query hook with no live channel — these lists change
  only when the user navigates back to them, so a refetch on focus is enough; no stream.
- A conversation: Server Component loads its event history; the client transcript seeds
  TanStack Query with that history, then `use-event-stream` resumes from the last event's id
  (`Last-Event-ID`) for anything after it, and the composer's send calls `use-turn-stream`,
  which appends status events transiently and, on the stored `reply`/`pending_review` event,
  pushes it into the same cached list the event stream would also deliver (ADR-031: the
  outcome's own event id makes this idempotent either way it arrives).
- A review detail: Server Component loads the proposal, customer messages, rule/warrant
  summary and `review_hash`/`review_revision`; the approve/decline dialog posts with the values
  it was rendered with, and a 409 (stale/decided/expired) is shown as "this review changed,
  reloading" and triggers a refetch, never a silent retry with new values.

**Error-state mapping (surfaced to the user, not swallowed):** 429 shows its reason
(`rate`/`daily`/`demo_budget`) and a countdown from `Retry-After`; 409 on send shows "a reply is
already in progress"; 409 on approve/decline shows "this review changed" per above; 404 (ADR-020's
identical response) renders the same "not found" for a missing or a foreign id, never a
distinguishing message; 503 with `Retry-After` shows "the server is busy, retrying."

**New dependencies** (to be approved before installing, same as ADR-031's rule for its own):
`next`, `react`, `typescript`, `@clerk/nextjs`, `tailwindcss`, `@tanstack/react-query` (+
devtools in dev only), shadcn/ui's generated component files (not a runtime package).

## Consequences
- New: `web/` (doesn't exist yet), the layout above, no changes to any already-locked ADR.
- The customer and reviewer bundles are code-split by route but share one deploy, one Clerk
  config and one stream/status-badge layer.
- A page's "cold" and "live" data must agree on shape; the merge happens once, in the stream
  hooks, not per screen.
- Test tooling for `web/` isn't decided by this ADR (it's a build-time default, not an
  architecture choice): Playwright for the two end-to-end flows (send a message through to a
  stored reply; approve/decline a review) and Vitest + React Testing Library for components —
  confirm before scaffolding, not a separate ADR.
- `KNOWN_TRADEOFFS.md`: no SSR beyond the first load (everything after is client-merged); the
  middleware role-gate is UX only, not a security boundary (ADR-003 already said the frontend
  never is); shadcn's generated files need manual upkeep, there's no `npm update` for them.
- **Revisit if:** the two screens' shared code shrinks to almost nothing and a reviewer console
  needs its own network boundary (Part 4 B); a screen's cold and live data turn out to always be
  the same query, making the RSC/client split not worth keeping (Part 1 C).

## Interview-ready summary
"The frontend was a clean slate, so I had four real choices to make, not implementation
details. Pages that load data that won't change on their own — a review queue, a conversation's
past messages — render server-side first, so there's no spinner for something that's already
settled; anything live, the turn's own stream and the conversation's event stream, is a Client
Component that seeds from that server payload and then merges what the stream sends. For the
merge itself I used TanStack Query's cache as the single place a server-pushed event lands,
because the pattern repeats in both the chat and the review queue, and hand-writing dedup and
resume logic per screen is exactly the kind of edge case that's easy to get wrong once, let
alone twice. Styling is Tailwind and shadcn's copied-in primitives, because this UI has a lot of
small states — four reply templates, four error codes to show honestly — and I wanted to own
that component code, not fight a library's theme to get there. And it's one Next.js app with
role-gated routes, not two, because the actual security boundary is already FastAPI re-checking
the role on every request; the frontend split is UX, and splitting the app wouldn't change that.
Two separate apps would be the right call if the reviewer console had to live on a restricted
network a public demo can't reach."
