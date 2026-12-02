# ADR-037: Deploying the Guarded Support Agent

**Status:** Draft (2026-12-02). **Blocked:** can't be decided until ADR-025 S8 picks and verifies
the production models (see *What blocks this*). Free-tier terms below were checked on
2026-12-02 from public pages and third-party summaries that partly conflict; each is re-checked
on the provider's own pricing page before anything is created.

**Builds on:** ADR-007 (two Python services plus `web/`, Dockerfiles, production images with no
test code), ADR-025 (free tiers only; S3: an unverified model refuses to start under
`APP_ENV=production`; S8: the measured model comparison that writes `verified_models.json`),
ADR-031 (the API's demo reserve and shared ceiling), ADR-003 (Clerk), ADR-021 (refund-api's
key-retention floor, run on every deployment), ADR-019 (demo seed).

## Context

What has to run, all the time:

| Process | Why it can't sleep |
|---|---|
| `agent.api` (FastAPI, SSE) | the chat and reviewer API |
| `agent.worker` | claims approved runs and sends refunds; asleep means approved refunds never go out |
| the reconciler and refund-api's processes | resolve unknown outcomes; ADR-016's alerts assume they run |
| Postgres (two databases, per ADR-005) | everything |
| `web` (Next.js) | the UI; stateless, can live anywhere |

Constraints: zero budget and no card charges (one account per provider); always-on background
workers; HTTPS for the API (Clerk tokens, SSE); the S3 startup check; Groq's demo reserve; the
whole thing reachable by a URL, per the brief.

## Options Considered (draft)

### Option A: One always-free VM running the Compose stack, `web` on Vercel Hobby — LEANING
- **How it works:** an Oracle Cloud Always Free Ampere (Arm) VM runs the production images and
  Postgres with Docker Compose; HTTPS through a Cloudflare Tunnel (no open ports, free) or Caddy
  with a domain; `web` on Vercel's Hobby plan (non-commercial personal use, which a portfolio
  demo is) pointing at the API's URL.
- **Pros:** the only option where every process runs always-on at $0; the same Compose file as
  local development, so what's tested is what runs; Postgres has no 30-day expiry.
- **Cons:** we run the box: OS updates, Postgres backups, disk, restarts. The Arm images must
  build for `linux/arm64` (a CI change). Oracle's terms are moving: reports say the Always Free
  A1 allowance was halved in June 2026 (to 2 OCPU / 12 GB; Oracle's own page still showed 4 / 24
  when checked), A1 capacity is often unavailable in popular regions, and idle instances can be
  reclaimed. Account creation needs a card for verification.
- **Cost:** $0 if the account stays within Always Free.

### Option B: Render free web services and free Postgres — rejected
- **Why not:** free instances are web services only (no background workers) and sleep when idle;
  free Postgres expires 30 days after creation, with no backups. The worker would have to move
  into the API process, which changes ADR-014's design for a hosting limit.
- **When it WOULD be the better choice:** a paid Starter plan (always-on worker, persistent
  Postgres) as the low-ops version of Option A.

### Option C: Fly.io — rejected on budget
- **Why not:** new accounts get a short trial, then pay-as-you-go with a card (the old free
  allowance is legacy, for existing accounts only); the smallest always-on machine is about
  $2/month, times several processes.
- **When it WOULD be the better choice:** with a small budget, as the simplest always-on
  multi-process host with managed TLS.

### Option D: Cloud Run plus Neon serverless Postgres — rejected for now
- **How it works:** the API on Cloud Run (scales to zero, a monthly free allowance), the worker
  as a scheduled Cloud Run job, Postgres on Neon's free plan (1 GB per project, compute that
  suspends after 5 minutes idle).
- **Pros:** managed, no box to patch; free allowances fit a demo's traffic.
- **Cons:** the worker becomes a polling job (a redesign of ADR-014's loop and its lease
  timings); cold starts on both API and database inside the turn's deadline; SSE on a
  scale-to-zero platform; a GCP billing account with a card.
- **When it WOULD be the better choice:** if the worker were already job-shaped, or the demo
  needed no background work.

### Option E: Koyeb's free instance — rejected
- **Why not:** one free instance per organization (one process, not five), 512 MB, sleeps when
  idle; reports of a card hold since early 2026.

## What blocks this

1. **ADR-025 S8 (the model comparison) hasn't run**, so `verified_models.json` is empty and the
   agent refuses to start with `APP_ENV=production` (ADR-025 S3, by design). Either S8 runs
   first (the plan: after the ADR-033 B and ADR-035 re-records, since each changes the turn
   fingerprint a verification is tied to), or this ADR decides explicitly to deploy without the
   production flag. The second is a shortcut that would go in `KNOWN_TRADEOFFS.md`.
2. **Accounts the user creates** (never Claude): the host, Cloudflare (if the tunnel is used),
   Vercel, and Clerk's production instance or an explicit decision to demo on Clerk's
   development instance (which shows a banner).
3. **Arm images:** if Option A, CI builds and checks `linux/arm64` production images.

## Decision

Not yet. Lean: **Option A**, re-checking Oracle's current Always Free terms the day the account
is created, with Option B's paid Starter plan as the fallback if a small budget ever appears.

## Interview-ready summary (draft)

"The hard constraint wasn't price, it was that the agent has background workers that must
never sleep: an approved refund is sent by a worker, not the API. Most free tiers either sleep
idle services or don't allow background workers at all, so the only $0 option that runs
everything always-on was one free VM running the same Compose stack as development, with the
frontend on Vercel. The trade is that I operate the box. With a few dollars a month I'd take a
managed host instead."

Sources checked 2026-12-02: [Render free tier](https://render.com/docs/free),
[Render Postgres plans](https://render.com/docs/postgresql-refresh),
[Fly.io free trial](https://fly.io/docs/about/free-trial/),
[Fly.io discontinued plans](https://fly.io/docs/about/discontinued-plans/),
[Oracle Always Free resources](https://docs.oracle.com/iaas/Content/FreeTier/resourceref.htm),
[InfoQ on the Oracle A1 cut](https://infoq.com/news/2026/07/oracle-cloud-free-tier-limits/),
[Neon free plan limits](https://neon.com/faqs/free-plan-limits-and-quotas),
[Cloud Run pricing](https://cloud.google.com/run/pricing),
[Koyeb instances](https://www.koyeb.com/docs/reference/instances),
[Vercel Hobby plan](https://vercel.com/docs/plans/hobby),
[Vercel fair use](https://vercel.com/docs/limits/fair-use-guidelines).
