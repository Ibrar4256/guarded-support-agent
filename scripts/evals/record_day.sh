#!/usr/bin/env bash
# One day's eval recording on Groq (ADR-025 S7's schedule, ADR-033 B, ADR-038): record the given
# suites in order within one UTC day's allowance, resuming each from its progress file. Run by the
# eval-record workflow (several times a day, in case a scheduled start is delayed or dropped) or by
# hand:
#   scripts/evals/record_day.sh [--root <checkout>] adversarial smoke
# Needs GROQ_API_KEY and the database settings (AGENT_DB_*_URL, POSTGRES_SUPERUSER*) in the
# environment. Optional: EVAL_DAILY_TOKENS (200000), EVAL_RESERVE_TOKENS (50000), SPENT_TODAY
# (tokens spent today outside this ledger, e.g. on another machine), EVAL_MODEL, EVAL_PAUSE.
#
# - A suite whose log in evals/progress already shows its final report is skipped.
# - evals/progress/spent_today.json is today's ledger (UTC): every run adds what it spent, so a
#   second run the same day records only what's left of the allowance, and exits at once when
#   nothing is. The workflow keeps evals/progress in the Actions cache between runs.
# - A recording run budgets only its own spend and counts its own suite's spend today, so each
#   suite's limit is the allowance minus what OTHER suites spent today; nothing is counted twice.
#   A finished run's report counts its whole run (all days): its spend now is the report total
#   minus the run's spend before this start.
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
say() { echo "record_day: $(date -u +%FT%TZ) $*" | tee -a "$progress/record_day.log"; }

books() {  # books <command> [args]: the day's accounting, in one place
  python3 - "$progress" "$@" <<'PY'
import datetime, glob, json, os, sys
folder, command, *args = sys.argv[1:]
today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
ledger_path = os.path.join(folder, "spent_today.json")

def ledger() -> int:
    try:
        data = json.load(open(ledger_path))
    except (OSError, ValueError):
        return 0
    return int(data.get("groq", 0)) if data.get("date") == today else 0

def progress(suite: str) -> dict | None:
    for path in glob.glob(os.path.join(folder, "*.json")):
        if path == ledger_path:
            continue
        data = json.load(open(path))
        identity = data.get("identity", {})
        if identity.get("suite") == suite and identity.get("replay_existing"):
            return data
    return None

if command == "ledger":  # today's spend so far: the ledger, or more if the caller says so
    print(max(ledger(), int(args[0])))
elif command == "suite_today":  # what this suite's own run has counted today
    data = progress(args[0])
    print(data["tokens_used_today"].get("groq", 0) if data and data["day"] == today else 0)
elif command == "suite_total":  # everything this suite's run has spent, all days
    data = progress(args[0])
    results = (data["results"] if isinstance(data["results"], list) else data["results"].values()) if data else []
    print(sum(r.get("spent", {}).get("groq", 0) for r in results))
elif command == "record":  # today's spend is now args[0]
    json.dump({"date": today, "groq": int(args[0])}, open(ledger_path, "w"))
PY
}

spent=$(books ledger "${SPENT_TODAY:-0}")
if [ $((daily - reserve - spent)) -le 0 ]; then
  say "today's allowance is already spent ($spent of $((daily - reserve))); nothing to record"
  exit 0
fi

cd "$agent"
uv sync --locked --quiet
status=0
for suite in "$@"; do
  log="$progress/record_$suite.log"
  if grep -q "^report: " "$log" 2>/dev/null; then
    say "$suite: already recorded ($(grep '^report: ' "$log" | tail -1))"
    continue
  fi
  own_today=$(books suite_today "$suite")
  others=$((spent - own_today))
  [ "$others" -ge 0 ] || others=0
  limit=$((daily - others))
  if [ $((limit - reserve - own_today)) -le 0 ]; then
    say "today's allowance is spent before $suite (spent $spent); stopping"
    break
  fi
  before=$(books suite_total "$suite")
  say "$suite: daily $limit, reserve $reserve (spent today $spent, $own_today of it by this suite)"
  EVAL_PROVIDER_DAILY_TOKENS="groq:$limit" EVAL_DEMO_RESERVE_TOKENS="groq:$reserve" \
    PYTHONPATH=testing uv run --quiet python -m agent_testing.evals \
    --suite "$suite" --mode record --model "$model" --k 3 --pause "$pause" --replay-existing \
    > "$log" 2>&1
  rc=$?
  if grep -q "^report: " "$log"; then
    total=$(grep -oE "live tokens by provider \{'groq': [0-9]+" "$log" | grep -oE "[0-9]+$" | tail -1)
    own_after=$((own_today + ${total:-0} - before))
  else
    own_after=$(books suite_today "$suite")
  fi
  spent=$((others + own_after))
  books record "$spent"
  say "$suite: exit $rc, $own_after today by this suite (today $spent)"
  if [ "$rc" -eq 3 ]; then
    # Why it stopped (budget, a failed provider call, an uncounted call): the runner's own line.
    grep -E "^stopped early: " "$log" | tail -1 | sed "s/^/record_day: $suite: /" || true
    break  # resume on the next run
  elif [ "$rc" -ne 0 ]; then
    status=$rc  # a recording error: read the log; stop rather than spend on the next suite
    tail -20 "$log"
    break
  fi
done
exit "$status"
