#!/usr/bin/env bash
# One day's eval recording on Groq (ADR-025 S7's schedule, ADR-033 B): record the given suites in
# order within one UTC day's allowance, resuming each from its progress file. Run daily, from the
# eval-record workflow or by hand:
#   scripts/evals/record_day.sh [--root <checkout>] adversarial smoke
# Needs GROQ_API_KEY and the database settings (AGENT_DB_*_URL, POSTGRES_SUPERUSER*) in the
# environment. Optional: EVAL_DAILY_TOKENS (200000), EVAL_RESERVE_TOKENS (50000), SPENT_TODAY
# (tokens already spent today by another run), EVAL_MODEL, EVAL_PAUSE.
#
# - A suite whose log in evals/progress already shows its final report is skipped.
# - Each recording run budgets only its own spend, so every later suite's daily limit is lowered
#   by what this script spent today. A finished run's report counts its whole run (all days), so
#   today's spend is read from the progress file, or as report total minus the run's earlier spend.
# - --replay-existing: a key that already exists replays (0 tokens); only missing keys are called.
set -uo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
if [ "${1:-}" = "--root" ]; then
  root="$(cd "$2" && pwd)"
  shift 2
fi
[ $# -gt 0 ] || { echo "usage: record_day.sh [--root <checkout>] <suite> [suite ...]" >&2; exit 2; }
: "${GROQ_API_KEY:?GROQ_API_KEY must be set}"

agent="$root/services/agent"
progress="$agent/evals/progress"
mkdir -p "$progress"
daily="${EVAL_DAILY_TOKENS:-200000}"
reserve="${EVAL_RESERVE_TOKENS:-50000}"
model="${EVAL_MODEL:-groq:openai/gpt-oss-120b}"
pause="${EVAL_PAUSE:-30}"
spent="${SPENT_TODAY:-0}"
say() { echo "record_day: $(date -u +%FT%TZ) $*" | tee -a "$progress/record_day.log"; }

progress_spend() {  # $1 suite, $2 total|today: tokens from that suite's replay-existing progress file
  python3 - "$progress" "$1" "$2" <<'PY'
import datetime, glob, json, sys
folder, suite, what = sys.argv[1:4]
today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
for path in glob.glob(f"{folder}/*.json"):
    data = json.load(open(path))
    identity = data.get("identity", {})
    if identity.get("suite") != suite or not identity.get("replay_existing"):
        continue
    if what == "today":
        print(data["tokens_used_today"].get("groq", 0) if data["day"] == today else 0)
    else:
        results = data["results"] if isinstance(data["results"], list) else data["results"].values()
        print(sum(r.get("spent", {}).get("groq", 0) for r in results))
    break
else:
    print(0)
PY
}

cd "$agent"
uv sync --locked --quiet
status=0
for suite in "$@"; do
  log="$progress/record_$suite.log"
  if grep -q "^report: " "$log" 2>/dev/null; then
    say "$suite: already recorded ($(grep '^report: ' "$log" | tail -1))"
    continue
  fi
  limit=$((daily - spent))
  if [ "$limit" -le "$reserve" ]; then
    say "today's allowance is spent before $suite (spent $spent); stopping"
    break
  fi
  before=$(progress_spend "$suite" total)
  say "$suite: daily $limit, reserve $reserve (spent today $spent, this run's earlier spend $before)"
  EVAL_PROVIDER_DAILY_TOKENS="groq:$limit" EVAL_DEMO_RESERVE_TOKENS="groq:$reserve" \
    PYTHONPATH=testing uv run --quiet python -m agent_testing.evals \
    --suite "$suite" --mode record --model "$model" --k 3 --pause "$pause" --replay-existing \
    > "$log" 2>&1
  rc=$?
  if grep -q "^report: " "$log"; then
    total=$(grep -oE "live tokens by provider \{'groq': [0-9]+" "$log" | grep -oE "[0-9]+$" | tail -1)
    used=$(( ${total:-0} - before ))
  else
    used=$(progress_spend "$suite" today)
  fi
  spent=$((spent + used))
  say "$suite: exit $rc, spent $used today (total today $spent)"
  if [ "$rc" -eq 3 ]; then
    break  # the day's budget: resume tomorrow
  elif [ "$rc" -ne 0 ]; then
    status=$rc  # a recording error: read the log; stop rather than spend on the next suite
    tail -20 "$log"
    break
  fi
done
exit "$status"
