#!/usr/bin/env bash
# One day's eval recording on one provider (ADR-025 S7's schedule, ADR-033 B, ADR-038, ADR-040
# S7): record the given suites in order within one UTC day's allowance, resuming each from its
# progress file. Run by the eval-record workflow (several times a day, in case a scheduled start is
# delayed or dropped) or by hand:
#   scripts/evals/record_day.sh [--root <checkout>] adversarial smoke
# Needs the model's provider key and the database settings (AGENT_DB_*_URL, POSTGRES_SUPERUSER*)
# in the environment. Optional: EVAL_MODEL (groq:openai/gpt-oss-120b; the provider is its prefix),
# EVAL_DAILY_TOKENS and EVAL_RESERVE_TOKENS (200000 and 50000 on Groq; required for any other
# provider, since a free tier's limit is never guessed), EVAL_DAILY_REQUESTS and
# EVAL_RESERVE_REQUESTS (both or neither), EVAL_K (3), EVAL_SCREENING (1: only the screening set),
# SPENT_TODAY (tokens spent today outside this ledger, e.g. on another machine), EVAL_PAUSE.
#
# - The defaults are the Groq recording's, file for file: its ledger key, its logs' names.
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

model="${EVAL_MODEL:-groq:openai/gpt-oss-120b}"
provider="${model%%:*}"
case "$provider" in
  groq) key_vars="GROQ_API_KEY"; default_daily=200000; default_reserve=50000 ;;
  gemini) key_vars="GEMINI_API_KEY" ;;
  cloudflare) key_vars="CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID" ;;
  openrouter) key_vars="OPENROUTER_API_KEY" ;;
  *) echo "record_day: unknown provider $provider in $model" >&2; exit 2 ;;
esac
for var in $key_vars; do
  [ -n "${!var:-}" ] || { echo "record_day: $var must be set for $provider" >&2; exit 2; }
done
daily="${EVAL_DAILY_TOKENS:-${default_daily:-}}"
reserve="${EVAL_RESERVE_TOKENS:-${default_reserve:-}}"
if [ -z "$daily" ] || [ -z "$reserve" ]; then
  echo "record_day: $provider needs EVAL_DAILY_TOKENS and EVAL_RESERVE_TOKENS (its free limit)" >&2
  exit 2
fi
if { [ -n "${EVAL_DAILY_REQUESTS:-}" ] && [ -z "${EVAL_RESERVE_REQUESTS:-}" ]; } ||
   { [ -z "${EVAL_DAILY_REQUESTS:-}" ] && [ -n "${EVAL_RESERVE_REQUESTS:-}" ]; }; then
  echo "record_day: EVAL_DAILY_REQUESTS and EVAL_RESERVE_REQUESTS go together" >&2
  exit 2
fi
k="${EVAL_K:-3}"
screening="${EVAL_SCREENING:-0}"
pause="${EVAL_PAUSE:-30}"
# The Groq recording's own names stay as they were; any other run gets its own, so two models
# recording into one branch never read each other's "already recorded".
variant=""
if [ "$model" != "groq:openai/gpt-oss-120b" ] || [ "$k" != 3 ] || [ "$screening" = 1 ]; then
  variant="_$(echo "${model}_k${k}$([ "$screening" = 1 ] && echo _screening)" | tr -c 'A-Za-z0-9._-' '_')"
fi

agent="$root/services/agent"
progress="$agent/evals/progress"
mkdir -p "$progress"
say() { echo "record_day: $(date -u +%FT%TZ) $*" | tee -a "$progress/record_day.log"; }

books() {  # books <command> [args]: the day's accounting, in one place
  python3 - "$progress" "$provider" "$model" "$k" "$@" <<'PY'
import datetime, glob, json, os, sys
folder, provider, model, k, command, *args = sys.argv[1:]
today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
ledger_path = os.path.join(folder, "spent_today.json")

def ledger() -> int:
    try:
        data = json.load(open(ledger_path))
    except (OSError, ValueError):
        return 0
    return int(data.get(provider, 0)) if data.get("date") == today else 0

def progress(suite: str) -> dict | None:
    for path in glob.glob(os.path.join(folder, "*.json")):
        if path == ledger_path:
            continue
        data = json.load(open(path))
        identity = data.get("identity", {})
        if (
            identity.get("suite") == suite
            and identity.get("replay_existing")
            and identity.get("model") == model
            and str(identity.get("k")) == k
        ):
            return data
    return None

if command == "ledger":  # today's spend so far: the ledger, or more if the caller says so
    print(max(ledger(), int(args[0])))
elif command == "suite_today":  # what this suite's own run has counted today
    data = progress(args[0])
    print(data["tokens_used_today"].get(provider, 0) if data and data["day"] == today else 0)
elif command == "suite_total":  # everything this suite's run has spent, all days
    data = progress(args[0])
    results = (data["results"] if isinstance(data["results"], list) else data["results"].values()) if data else []
    print(sum(r.get("spent", {}).get(provider, 0) for r in results))
elif command == "record":  # today's spend on this provider is now args[0]; others' stay
    try:
        data = json.load(open(ledger_path))
    except (OSError, ValueError):
        data = {}
    if data.get("date") != today:
        data = {"date": today}
    data[provider] = int(args[0])
    json.dump(data, open(ledger_path, "w"))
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
  log="$progress/record_$suite$variant.log"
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
  requests=()
  if [ -n "${EVAL_DAILY_REQUESTS:-}" ]; then
    requests=(EVAL_PROVIDER_DAILY_REQUESTS="$provider:$EVAL_DAILY_REQUESTS"
      EVAL_DEMO_RESERVE_REQUESTS="$provider:$EVAL_RESERVE_REQUESTS")
  fi
  extra=()
  [ "$screening" = 1 ] && extra+=(--screening)
  env "${requests[@]}" \
    EVAL_PROVIDER_DAILY_TOKENS="$provider:$limit" EVAL_DEMO_RESERVE_TOKENS="$provider:$reserve" \
    PYTHONPATH=testing uv run --quiet python -m agent_testing.evals \
    --suite "$suite" --mode record --model "$model" --k "$k" --pause "$pause" --replay-existing \
    "${extra[@]}" > "$log" 2>&1
  rc=$?
  if grep -q "^report: " "$log"; then
    total=$(grep -oE "live tokens by provider \{[^}]*'$provider': [0-9]+" "$log" | grep -oE "[0-9]+$" | tail -1)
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
