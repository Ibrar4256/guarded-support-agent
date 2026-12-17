#!/usr/bin/env python3
"""The screening plan (ADR-040 S6/S7): validate ``services/agent/evals/screening_plan.json`` and
split it into the scheduled workflow's two matrices.

    scripts/evals/screening_plan.py check  [--root <checkout>]
    scripts/evals/screening_plan.py matrix [--root <checkout>]   # {"record": [...], "capture": [...]}

A candidate is recorded (``record``) once its model has a tool-call proof on main, and gets a
proof capture (``capture``) while ``needs_proof`` is set and no proof exists. By default a run
screens (the screening set, k=1, smoke/adversarial/resolution); an entry may set ``k``,
``screening: false`` and ``suites`` for a finalist's full verification run (ADR-040 S1: every
case of every pinned suite at the pin's k). Refused: an unknown
provider, a branch outside ``screening-*``, a provider other than Groq without its daily tokens,
a request budget without its reserve, an OpenRouter id that isn't ``:free`` (a paid id is billed
even at a $0 balance), two candidates on one provider or one branch, and unknown keys. Standard
library only, so CI runs it without the agent's environment.
"""

import json
import re
import sys
from pathlib import Path

PROVIDERS = ("groq", "gemini", "cloudflare", "openrouter")
BRANCH = re.compile(r"screening-[a-z0-9][a-z0-9-]{0,60}")
KEYS = {
    "model", "branch", "daily_tokens", "reserve_tokens", "daily_requests", "reserve_requests",
    "needs_proof", "k", "screening", "suites",
}
SUITES = ("smoke", "adversarial", "resolution", "summary")
DEFAULT_SUITES = "smoke adversarial resolution"
PLAN = Path("services/agent/evals/screening_plan.json")
PROOFS = Path("services/agent/src/agent/llm/tool_call_proofs.json")


class PlanError(ValueError):
    pass


def _whole(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PlanError(f"{where} must be a whole number of at least 0")
    return value


def check(plan: object) -> list[dict]:
    if not isinstance(plan, dict) or set(plan) - {"about"} != {"candidates"}:
        raise PlanError("expected an object with 'candidates' (and optionally 'about')")
    candidates = plan["candidates"]
    if not isinstance(candidates, list):
        raise PlanError("candidates must be a list")
    seen_providers: dict[str, str] = {}
    seen_branches: set[str] = set()
    for n, item in enumerate(candidates):
        where = f"candidates[{n}]"
        if not isinstance(item, dict):
            raise PlanError(f"{where} must be an object")
        if unknown := set(item) - KEYS:
            raise PlanError(f"{where}: unknown keys {sorted(unknown)}")
        model = item.get("model")
        provider, colon, name = model.partition(":") if isinstance(model, str) else ("", "", "")
        if not colon or provider not in PROVIDERS or not name:
            raise PlanError(f"{where}.model must be provider:model with one of {PROVIDERS}")
        if provider == "openrouter" and not name.endswith(":free"):
            raise PlanError(f"{where}.model: only :free OpenRouter ids (a paid id is billed)")
        branch = item.get("branch")
        if not isinstance(branch, str) or BRANCH.fullmatch(branch) is None:
            raise PlanError(f"{where}.branch must match {BRANCH.pattern}")
        if branch in seen_branches:
            raise PlanError(f"{where}.branch {branch} is used twice")
        seen_branches.add(branch)
        if provider in seen_providers:
            raise PlanError(
                f"{where}: {provider} already has {seen_providers[provider]}; one candidate per "
                "provider at a time (its limits are shared, and each branch keeps its own ledger)"
            )
        seen_providers[provider] = model
        if provider != "groq" and ("daily_tokens" not in item or "reserve_tokens" not in item):
            raise PlanError(f"{where}: {provider} needs daily_tokens and reserve_tokens")
        for key in ("daily_tokens", "reserve_tokens", "daily_requests", "reserve_requests"):
            if key in item:
                _whole(item[key], f"{where}.{key}")
        if ("daily_requests" in item) != ("reserve_requests" in item):
            raise PlanError(f"{where}: daily_requests and reserve_requests go together")
        for flag in ("needs_proof", "screening"):
            if flag in item and not isinstance(item[flag], bool):
                raise PlanError(f"{where}.{flag} must be true or false")
        if "k" in item and (_whole(item["k"], f"{where}.k") < 1):
            raise PlanError(f"{where}.k must be at least 1")
        if "suites" in item:
            names = item["suites"].split() if isinstance(item["suites"], str) else []
            if not names or set(names) - set(SUITES) or len(set(names)) != len(names):
                raise PlanError(f"{where}.suites must be distinct names from {SUITES}")
    return candidates


def matrix(candidates: list[dict], proven: set[str]) -> dict[str, list[dict]]:
    record, capture = [], []
    for item in candidates:
        if item.get("needs_proof") and item["model"] not in proven:
            capture.append({"model": item["model"], "branch": item["branch"]})
            continue
        record.append(
            {
                "model": item["model"],
                "branch": item["branch"],
                "k": str(item.get("k", 1)),
                "screening": item.get("screening", True),
                "suites": item.get("suites", DEFAULT_SUITES),
                # Strings: the reusable workflow's inputs are strings ("" means its default).
                **{
                    key: str(item[key]) if key in item else ""
                    for key in ("daily_tokens", "reserve_tokens", "daily_requests", "reserve_requests")
                },
            }
        )
    return {"record": record, "capture": capture}


def main(argv: list[str]) -> int:
    root = Path(".")
    if len(argv) >= 3 and argv[1] == "--root":
        root = Path(argv[2])
    if not argv or argv[0] not in ("check", "matrix"):
        print(__doc__.strip().splitlines()[3], file=sys.stderr)
        return 2
    try:
        candidates = check(json.loads((root / PLAN).read_text(encoding="utf-8")))
        proofs = json.loads((root / PROOFS).read_text(encoding="utf-8"))["proofs"]
    except (OSError, ValueError, KeyError) as error:
        print(f"screening plan refused: {error}", file=sys.stderr)
        return 2
    if argv[0] == "check":
        print(f"screening plan ok: {len(candidates)} candidate(s)")
        return 0
    print(json.dumps(matrix(candidates, {p["model"] for p in proofs})))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
