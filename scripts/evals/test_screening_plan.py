#!/usr/bin/env python3
"""The screening plan's rules (ADR-040 S6/S7), each with a plan that breaks it; and the committed
plan itself. CI runs it; so can you: python3 scripts/evals/test_screening_plan.py"""

import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from screening_plan import PlanError, check, matrix  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CF = {"model": "cloudflare:@cf/x", "branch": "screening-cf", "daily_tokens": 1, "reserve_tokens": 0}
OR = {
    "model": "openrouter:a/b:free", "branch": "screening-or", "daily_tokens": 1,
    "reserve_tokens": 0, "daily_requests": 50, "reserve_requests": 0, "needs_proof": True,
}


def plan(*candidates: dict) -> dict:
    return {"about": "x", "candidates": [copy.deepcopy(c) for c in candidates]}


class Rules(unittest.TestCase):
    def test_a_good_plan_passes(self) -> None:
        self.assertEqual(len(check(plan(CF, OR))), 2)

    def refused(self, broken: dict, message: str) -> None:
        with self.assertRaisesRegex(PlanError, message):
            check(broken)

    def test_each_rule_refuses_its_break(self) -> None:
        cases = [
            ({**CF, "model": "ollama:x"}, "provider:model"),
            ({**CF, "model": "cloudflare:"}, "provider:model"),
            ({**CF, "branch": "main"}, "branch must match"),
            ({**CF, "branch": "adr-035-kb-search"}, "branch must match"),
            ({k: v for k, v in CF.items() if k != "daily_tokens"}, "needs daily_tokens"),
            ({**CF, "daily_tokens": -1}, "at least 0"),
            ({**CF, "daily_tokens": True}, "at least 0"),
            ({**CF, "daily_requests": 5}, "go together"),
            ({**CF, "needs_proof": "yes"}, "true or false"),
            ({**CF, "surprise": 1}, "unknown keys"),
            ({**OR, "model": "openrouter:a/b"}, "only :free"),
            ({**CF, "k": 0}, "k must be at least 1"),
            ({**CF, "k": "3"}, "at least 0"),
            ({**CF, "screening": "no"}, "true or false"),
            ({**CF, "suites": "smoke chaos"}, "distinct names"),
            ({**CF, "suites": "smoke smoke"}, "distinct names"),
            ({**CF, "suites": ""}, "distinct names"),
        ]
        for broken, message in cases:
            with self.subTest(message=message, broken=broken):
                self.refused(plan(broken), message)

    def test_two_candidates_on_one_provider_are_refused(self) -> None:
        self.refused(plan(CF, {**CF, "model": "cloudflare:@cf/y", "branch": "screening-cf2"}),
                     "one candidate per provider")

    def test_one_branch_twice_is_refused(self) -> None:
        self.refused(plan(CF, {**OR, "branch": "screening-cf"}), "used twice")

    def test_groq_may_rely_on_its_default_budget(self) -> None:
        check(plan({"model": "groq:openai/gpt-oss-20b", "branch": "screening-groq"}))

    def test_the_file_shape_is_checked(self) -> None:
        self.refused({"candidates": {}}, "must be a list")
        self.refused({"candidates": [], "extra": 1}, "expected an object")


class Matrix(unittest.TestCase):
    def test_an_unproven_candidate_needing_a_proof_is_captured_not_recorded(self) -> None:
        split = matrix(check(plan(CF, OR)), proven={"cloudflare:@cf/x"})
        self.assertEqual([c["model"] for c in split["record"]], ["cloudflare:@cf/x"])
        self.assertEqual(split["capture"], [{"model": "openrouter:a/b:free", "branch": "screening-or"}])

    def test_once_proven_it_is_recorded_with_its_budgets_as_strings(self) -> None:
        split = matrix(check(plan(OR)), proven={"openrouter:a/b:free"})
        self.assertEqual(split["capture"], [])
        self.assertEqual(
            split["record"],
            [{"model": "openrouter:a/b:free", "branch": "screening-or", "k": "1", "screening": True,
              "suites": "smoke adversarial resolution", "daily_tokens": "1",
              "reserve_tokens": "0", "daily_requests": "50", "reserve_requests": "0"}],
        )

    def test_a_verification_entry_runs_every_case_at_its_k_on_its_suites(self) -> None:
        full = {**CF, "k": 3, "screening": False, "suites": "resolution adversarial smoke summary"}
        (row,) = matrix(check(plan(full)), {"cloudflare:@cf/x"})["record"]
        self.assertEqual((row["k"], row["screening"], row["suites"]),
                         ("3", False, "resolution adversarial smoke summary"))

    def test_a_missing_budget_becomes_an_empty_string_the_recorder_reads_as_its_default(self) -> None:
        (row,) = matrix(check(plan({"model": "groq:m", "branch": "screening-g"})), set())["record"]
        self.assertEqual(row["daily_requests"], "")


class Committed(unittest.TestCase):
    def test_the_committed_plan_is_valid_and_splits(self) -> None:
        out = subprocess.run(
            [sys.executable, str(ROOT / "scripts/evals/screening_plan.py"), "matrix", "--root", str(ROOT)],
            capture_output=True, text=True, check=True,
        ).stdout
        split = json.loads(out)
        self.assertEqual(set(split), {"record", "capture"})


if __name__ == "__main__":
    unittest.main(verbosity=1)
