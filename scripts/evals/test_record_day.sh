#!/usr/bin/env bash
# The day's accounting in record_day.sh, checked against a stub recorder (no Groq, no database):
# a fresh day, a second run the same day, a partial day resumed (no double count), a suite that
# finishes then the next one, yesterday's ledger, and an early stop naming its reason. CI runs it; so can you:
#   scripts/evals/test_record_day.sh
set -euo pipefail
script="$(cd "$(dirname "$0")" && pwd)/record_day.sh"
T="$(mktemp -d)"
trap 'rm -rf "${T:?}"' EXIT
export T
P="$T/root/services/agent/evals/progress"
mkdir -p "$T/bin" "$T/plan" "$P"
cat > "$T/bin/uv" <<'EOF'
#!/usr/bin/env python3
import datetime, json, os, sys
args = sys.argv[1:]
if args[0] == "sync":
    sys.exit(0)
suite = args[args.index("--suite") + 1]
T = os.environ["T"]
prog = os.path.join(T, "root/services/agent/evals/progress")
with open(os.path.join(T, "calls.log"), "a") as f:
    f.write(f"{suite} {os.environ['EVAL_PROVIDER_DAILY_TOKENS']}\n")
kind, n = open(os.path.join(T, "plan", suite)).read().strip().split(":")
path = os.path.join(prog, f"{suite}.json")
today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
if kind in ("stop", "fail"):
    data = json.load(open(path)) if os.path.exists(path) else {
        "identity": {"suite": suite, "replay_existing": True}, "results": [], "day": today,
        "tokens_used_today": {}}
    if data["day"] != today:
        data["day"], data["tokens_used_today"] = today, {}
    grow = int(n) - data["tokens_used_today"].get("groq", 0)
    data["tokens_used_today"] = {"groq": int(n)}
    data["results"].append({"spent": {"groq": grow}})
    json.dump(data, open(path, "w"))
    if kind == "stop":
        print("stopped early: groq had 1 failed provider call(s); progress: x")
    sys.exit(3 if kind == "stop" else 1)
if os.path.exists(path):
    os.remove(path)
print(f"usage: live tokens by provider {{'groq': {n}}}")
print("report: /fake/report.json")
EOF
chmod +x "$T/bin/uv"

run() { PATH="$T/bin:$PATH" GROQ_API_KEY=stub bash "$script" --root "$T/root" "$@" > /dev/null 2>&1 || true; }
said() { PATH="$T/bin:$PATH" GROQ_API_KEY=stub bash "$script" --root "$T/root" "$@" 2>/dev/null || true; }
clean() { rm -f "${P:?}"/*; : > "$T/calls.log"; }
ledger() { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['groq'])" "$P/spent_today.json"; }
expect() { [ "$1" = "$2" ] || { echo "FAIL: $3: got '$1', want '$2'" >&2; exit 1; }; echo "ok: $3"; }
yday="$(python3 -c 'import datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(days=1)).date())')"

clean; echo "stop:150000" > "$T/plan/adversarial"; run adversarial smoke
expect "$(ledger)" 150000 "a fresh day records up to the allowance"
: > "$T/calls.log"; run adversarial smoke
expect "$(wc -l < "$T/calls.log" | tr -d ' ')" 0 "a second run the same day starts no recorder"

clean; echo "fail:60000" > "$T/plan/adversarial"; run adversarial
echo "stop:150000" > "$T/plan/adversarial"; : > "$T/calls.log"; run adversarial
expect "$(cat "$T/calls.log")" "adversarial groq:200000" "a resumed suite's own spend isn't counted twice"
expect "$(ledger)" 150000 "the resumed day ends at the allowance"

clean
python3 -c "import json,sys; json.dump({'identity':{'suite':'adversarial','replay_existing':True},'results':[{'spent':{'groq':290000}}],'day':sys.argv[2],'tokens_used_today':{'groq':150000}}, open(sys.argv[1],'w'))" "$P/adversarial.json" "$yday"
echo "finish:300000" > "$T/plan/adversarial"; echo "stop:140000" > "$T/plan/smoke"; run adversarial smoke
expect "$(sed -n 2p "$T/calls.log")" "smoke groq:190000" "a finished run counts only today's share"

clean; echo "{\"date\": \"$yday\", \"groq\": 150000}" > "$P/spent_today.json"
echo "stop:150000" > "$T/plan/adversarial"; run adversarial
expect "$(cat "$T/calls.log")" "adversarial groq:200000" "yesterday's ledger doesn't count today"

clean; echo "stop:150000" > "$T/plan/adversarial"
expect "$(said adversarial | grep -c 'record_day: adversarial: stopped early: groq had 1 failed')" 1 \
  "an early stop says why in the workflow log"
