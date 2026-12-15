#!/usr/bin/env bash
# The day's accounting in record_day.sh, checked against a stub recorder (no Groq, no database):
# a fresh day, a second run the same day, a partial day resumed (no double count), a suite that
# finishes then the next one, yesterday's ledger, an early stop naming its reason, and other
# providers (ADR-040 S7): their own budgets, ledger keys and log names, screening and requests. CI runs it; so can you:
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
model = args[args.index("--model") + 1]
k = int(args[args.index("--k") + 1])
provider = model.split(":")[0]
T = os.environ["T"]
prog = os.path.join(T, "root/services/agent/evals/progress")
with open(os.path.join(T, "calls.log"), "a") as f:
    f.write(f"{suite} {os.environ['EVAL_PROVIDER_DAILY_TOKENS']}\n")
with open(os.path.join(T, "argv.log"), "a") as f:
    extra = [a for a in args if a == "--screening"]
    req = os.environ.get("EVAL_PROVIDER_DAILY_REQUESTS", "-")
    if "EVAL_DEMO_RESERVE_REQUESTS" in os.environ:
        req += "/" + os.environ["EVAL_DEMO_RESERVE_REQUESTS"].split(":")[1]
    f.write(f"{suite} {model} k={k} {' '.join(extra) or '-'} requests={req}\n")
kind, n, *r = open(os.path.join(T, "plan", suite)).read().strip().split(":")
r = int(r[0]) if r else 0  # requests this run uses (today's total for stop/fail, like n)
path = os.path.join(prog, f"{suite}_{provider}_{k}.json")
today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
if kind in ("stop", "fail"):
    data = json.load(open(path)) if os.path.exists(path) else {
        "identity": {"suite": suite, "replay_existing": True, "model": model, "k": k},
        "results": [], "day": today, "tokens_used_today": {}}
    if data["day"] != today:
        data["day"], data["tokens_used_today"], data["requests_used_today"] = today, {}, {}
    grow = int(n) - data["tokens_used_today"].get(provider, 0)
    rgrow = r - data.get("requests_used_today", {}).get(provider, 0)
    data["tokens_used_today"] = {provider: int(n)}
    data["requests_used_today"] = {provider: r}
    data["results"].append({"spent": {provider: grow}, "requests": {provider: rgrow}})
    json.dump(data, open(path, "w"))
    if kind == "stop":
        print("stopped early: groq had 1 failed provider call(s); progress: x")
    sys.exit(3 if kind == "stop" else 1)
if os.path.exists(path):
    os.remove(path)
print(f"usage: live tokens by provider {{'{provider}': {n}}}; live requests by provider {{'{provider}': {r}}}")
print("report: /fake/report.json")
EOF
chmod +x "$T/bin/uv"

run() { PATH="$T/bin:$PATH" GROQ_API_KEY=stub bash "$script" --root "$T/root" "$@" > /dev/null 2>&1 || true; }
said() { PATH="$T/bin:$PATH" GROQ_API_KEY=stub bash "$script" --root "$T/root" "$@" 2>/dev/null || true; }
clean() { rm -f "${P:?}"/*; : > "$T/calls.log"; : > "$T/argv.log"; }
ledger() { python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], 0))" "$P/spent_today.json" "${1:-groq}"; }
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
python3 -c "import json,sys; json.dump({'identity':{'suite':'adversarial','replay_existing':True,'model':'groq:openai/gpt-oss-120b','k':3},'results':[{'spent':{'groq':290000}}],'day':sys.argv[2],'tokens_used_today':{'groq':150000}}, open(sys.argv[1],'w'))" "$P/adversarial_groq_3.json" "$yday"
echo "finish:300000" > "$T/plan/adversarial"; echo "stop:140000" > "$T/plan/smoke"; run adversarial smoke
expect "$(sed -n 2p "$T/calls.log")" "smoke groq:190000" "a finished run counts only today's share"

clean; echo "{\"date\": \"$yday\", \"groq\": 150000}" > "$P/spent_today.json"
echo "stop:150000" > "$T/plan/adversarial"; run adversarial
expect "$(cat "$T/calls.log")" "adversarial groq:200000" "yesterday's ledger doesn't count today"

clean; echo "stop:150000" > "$T/plan/adversarial"
expect "$(said adversarial | grep -c 'record_day: adversarial: stopped early: groq had 1 failed')" 1 \
  "an early stop says why in the workflow log"

# --- other providers (ADR-040 S7) -----------------------------------------------------------
CF="cloudflare:@cf/openai/gpt-oss-20b"
cf() { PATH="$T/bin:$PATH" CLOUDFLARE_API_TOKEN=stub CLOUDFLARE_ACCOUNT_ID=stub EVAL_MODEL="$CF" \
  bash "$script" --root "$T/root" "$@" > /dev/null 2>&1; }

clean; echo "stop:150000" > "$T/plan/adversarial"; run adversarial
echo "finish:9000" > "$T/plan/adversarial"
code=0; cf adversarial || code=$?
expect "$code" 2 "another provider without its daily tokens is refused"
expect "$(wc -l < "$T/argv.log" | tr -d ' ')" 1 "and starts no recorder"
code=0; EVAL_DAILY_TOKENS=40000 EVAL_RESERVE_TOKENS=0 PATH="$T/bin:$PATH" EVAL_MODEL="$CF" \
  bash "$script" --root "$T/root" adversarial > /dev/null 2>&1 || code=$?
expect "$code" 2 "another provider without its key is refused"

EVAL_DAILY_TOKENS=40000 EVAL_RESERVE_TOKENS=5000 cf adversarial || true
expect "$(sed -n 2p "$T/calls.log")" "adversarial cloudflare:40000" "Groq's spend today doesn't lower another provider's"
expect "$(ledger cloudflare) $(ledger groq)" "9000 150000" "each provider keeps its own ledger key"
expect "$(ls "$P" | grep -c '^record_adversarial_cloudflare')" 1 "another model's log has its own name"
: > "$T/argv.log"; EVAL_DAILY_TOKENS=40000 EVAL_RESERVE_TOKENS=5000 cf adversarial || true
expect "$(wc -l < "$T/argv.log" | tr -d ' ')" 0 "its own finished log marks it recorded"

clean; echo "finish:50" > "$T/plan/smoke"
EVAL_DAILY_TOKENS=40000 EVAL_RESERVE_TOKENS=0 EVAL_K=1 EVAL_SCREENING=1 \
  EVAL_DAILY_REQUESTS=50 EVAL_RESERVE_REQUESTS=5 cf smoke || true
expect "$(cat "$T/argv.log")" "smoke $CF k=1 --screening requests=cloudflare:50/5" \
  "screening passes k, --screening and the request budget"
code=0; EVAL_DAILY_TOKENS=40000 EVAL_RESERVE_TOKENS=0 EVAL_DAILY_REQUESTS=50 cf smoke || code=$?
expect "$code" 2 "a request budget without its reserve is refused"

clean; echo "finish:7" > "$T/plan/smoke"; run smoke
expect "$(ls "$P" | grep -c '^record_smoke.log$')" 1 "the Groq recording keeps its log's name"
expect "$(cat "$T/argv.log")" "smoke groq:openai/gpt-oss-120b k=3 - requests=groq:100/15" \
  "the Groq recording keeps its command line, now with its request budget (100, 15 kept)"

clean; echo "stop:20000" > "$T/plan/adversarial"
EVAL_DAILY_TOKENS=40000 EVAL_RESERVE_TOKENS=0 cf adversarial || true
LLAMA="cloudflare:@cf/meta/llama-3.3-70b-instruct-fp8-fast"
EVAL_DAILY_TOKENS=40000 EVAL_RESERVE_TOKENS=0 PATH="$T/bin:$PATH" CLOUDFLARE_API_TOKEN=stub \
  CLOUDFLARE_ACCOUNT_ID=stub EVAL_MODEL="$LLAMA" bash "$script" --root "$T/root" adversarial \
  > /dev/null 2>&1 || true
expect "$(sed -n 2p "$T/calls.log")" "adversarial cloudflare:20000" \
  "two models on one provider share its day, and neither counts the other's run as its own"

# --- the Groq demo's request reserve (ADR-025 S7, Groq's 100 requests a day) ---------------------
rledger() { python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('groq:requests', 0))" "$P/spent_today.json"; }
clean; echo "finish:20000:60" > "$T/plan/resolution"; echo "stop:9000:25" > "$T/plan/adversarial"
run resolution adversarial
expect "$(sed -n 2p "$T/argv.log" | grep -oE 'requests=[^ ]+')" "requests=groq:40/15" \
  "a suite finishing mid-day leaves the next only the day's other requests"
expect "$(rledger)" 85 "the day's requests add up across suites"
: > "$T/argv.log"; run resolution adversarial
expect "$(wc -l < "$T/argv.log" | tr -d ' ')" 0 "with 85 of 100 used, the 15 kept for the demo aren't recorded with"
clean; echo "{\"date\": \"$(date -u +%F)\", \"groq\": 0, \"groq:requests\": 90}" > "$P/spent_today.json"
echo "stop:100:5" > "$T/plan/adversarial"; run adversarial
expect "$(wc -l < "$T/argv.log" | tr -d ' ')" 0 "a day already past the reserve starts no recorder"
