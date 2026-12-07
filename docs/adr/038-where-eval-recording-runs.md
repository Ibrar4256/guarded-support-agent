# ADR-038: Where the Daily Eval Recording Runs

**Status:** Accepted (2026-12-06), Option A. Built: `.github/workflows/eval-record.yml` and
`scripts/evals/record_day.sh`.

**Builds on:** ADR-025 S7 (free-tier daily budget with a demo reserve; a recording run stops at
the budget and the same command resumes it the next day), ADR-026 (progress files, recording
keys), ADR-030 (the replay gate), ADR-033 B (the first multi-day re-record, and
`--replay-existing`).

## Context

A full re-record takes about four Groq days, and nothing resumed it automatically: each day's run
stops at the budget and waits for someone to start it again. During ADR-033 B's re-record that
lost two days (2026-12-04 and 05) and twice lost a run when the session that started it ended. A
laptop schedule also loses every day the laptop is off or asleep at the scheduled time.

Constraints: zero budget; the Groq key never leaves a secret store; recordings must end up
committed (they are what CI replays); one recorder at a time per provider (two would spend the
same day twice); a run must be resumable after any interruption.

## Options Considered

### Option A: A scheduled GitHub Actions workflow — CHOSEN
- **How it works:** a workflow on `main` runs daily at 00:30 UTC (and on demand). It checks out
  `main` (for the script) and the recording branch side by side, starts Postgres exactly as CI
  does, restores the progress folder from the Actions cache, runs `record_day.sh` for the
  remaining suites, saves the progress folder back, refuses to push anything containing a
  credential string, and commits the new recordings to the recording branch.
- **Pros:** runs whether or not any computer of ours is on; free (the repo is public, so standard
  runners aren't metered); no model in the loop, just a script; reuses CI's own Postgres setup; a
  concurrency group keeps it to one recorder; every day leaves a commit and a log.
- **Cons:** scheduled workflows run only from the default branch, so the workflow lands on `main`
  before the recording branch is merged; a cron start can be delayed at busy times; the cache is
  evicted after 7 days unused (harmless: with `--replay-existing` a lost progress file costs only
  replay time, never tokens); pushing from CI to a branch someone also pushes to locally needs a
  pull first.

### Option B: A scheduled Claude Code cloud agent (routine) — rejected
- **How it works:** a cloud agent runs the same steps on a schedule.
- **Pros:** can react to surprises (read a failing log, decide to stop).
- **Cons:** uses Claude usage every day for a deterministic job; depends on the cloud environment
  running Docker for Postgres; an agent deciding what to commit is more to trust than a script.
- **When it WOULD be the better choice:** a recording that regularly needs judgement mid-run, or a
  private repo where Actions minutes cost more than the agent.

### Option C: A cron job on the developer's laptop — rejected (used as a stopgap)
- **Pros:** no secret leaves the machine; the dev database and checkout are right there.
- **Cons:** skips every day the laptop is off or asleep; dies with reboots; the scripts lived in a
  temporary folder that a reboot cleared.
- **When it WOULD be the better choice:** a private repo with a paid provider key that must not be
  stored anywhere else.

### Option D: Start it by hand each day — rejected
- **Cons:** every forgotten day is a lost day; that's how two were lost.

## Decision

Option A. The laptop cron is removed once the workflow is on `main` and the secret is set, so the
two never spend the same day.

## Hardening after the first week (2026-12-07)

- The first scheduled run, set for 00:30 UTC, started at 08:45 UTC: GitHub starts scheduled
  workflows best-effort and queues them behind load, worst at the start of the hour. The workflow
  now starts three times a day, at off-peak minutes (01:17, 09:47, 17:17 UTC), so a delayed or
  dropped start doesn't lose the day.
- `evals/progress/spent_today.json` is a ledger of the UTC day's spend, kept in the cached progress
  folder: a later run the same day records only what's left, and exits before starting a recorder
  when nothing is. Each suite's limit is the allowance minus what *other* suites spent today, since
  the recorder already counts its own suite's spend (counting it again starved a resumed run).
- `scripts/evals/test_record_day.sh` checks that accounting against a stub recorder (a fresh day,
  a second run, a resumed suite, a finishing suite, yesterday's ledger) in CI's boundary job;
  planting the double count fails it.

## Consequences

- The `GROQ_API_KEY` repository secret exists (added by the owner). Scheduled runs have it; pull
  requests from forks don't.
- The recording branch receives commits from `eval-recorder`; pull before pushing to it by hand.
- **Revisit if:** the repo goes private (minutes become metered), recordings need a paid provider
  whose key shouldn't sit in GitHub, or a re-record needs judgement mid-run (Option B).

## Interview-ready summary

"The free tier gives about a quarter of a full re-record per day, so a re-record is a four-day
job, and I lost two of those days because nothing restarted it. I moved it to a scheduled GitHub
Actions job: free for a public repo, no computer of mine has to be on, it starts Postgres exactly
like CI, keeps the day-to-day progress in the Actions cache, and commits the recordings back. I
didn't use a scheduled AI agent because the job is deterministic: a script is cheaper and easier
to trust with a commit."
