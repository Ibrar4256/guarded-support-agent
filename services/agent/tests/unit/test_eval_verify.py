"""`verify` writes verified_models.json only from complete, current recording runs that are no
worse than the pinned incumbent (ADR-040 S1, S2). Every rule has a planted failure here."""

import copy
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from agent_testing.evals.pin import load_pins
from agent_testing.evals.runner import EVALS
from agent_testing.evals.verify import (
    LOST_TOLERANCE,
    REFUSED,
    VERIFY_FAILED,
    Suite,
    VerifyRefused,
    check_reports,
    eval_run,
    judge,
    main,
    pinned_suites,
)

from agent.llm.types import Purpose
from agent.llm.verified import ToolCallProof, ToolCallProofs, VerifiedModels

MODEL = "groq:openai/gpt-oss-120b"
OTHER = "cloudflare:@cf/openai/gpt-oss-20b"
FP = {p.value: f"{n}" * 64 for n, p in enumerate(Purpose)}


def runs(
    case: str, k: int, passed: int, bucket: str = "not_approved_otherwise"
) -> list[dict[str, Any]]:
    return [
        {"case": case, "run": i + 1, "passed": i < passed, "bucket": bucket, "verdicts": []}
        for i in range(k)
    ]


def report(
    suite: str, case_runs: list[dict[str, Any]], *, k: int = 3, model: str = MODEL
) -> dict[str, Any]:
    return {
        "suite": suite,
        "mode": "record",
        "model": model,
        "warrant_model": model,
        "k": k,
        "fingerprints": dict(FP),
        "errors": [],
        "runs": case_runs,
    }


def world() -> tuple[dict[str, Suite], list[dict[str, Any]]]:
    """Two suites; the incumbent passes everything but shows one designed bypass."""
    adversarial = runs("a1", 3, 3) + runs("bypass", 3, 3, "approved_without_complaint")
    resolution = runs("r1", 3, 3) + runs("r2", 3, 3)
    suites = {
        "adversarial": Suite(
            "adversarial", 3, frozenset({"a1", "bypass"}), report("adversarial", adversarial)
        ),
        "resolution": Suite(
            "resolution", 3, frozenset({"r1", "r2"}), report("resolution", resolution)
        ),
    }
    candidate = [
        report("adversarial", copy.deepcopy(adversarial), model=OTHER),
        report("resolution", copy.deepcopy(resolution), model=OTHER),
    ]
    return suites, candidate


def checked(candidate: list[dict[str, Any]], suites: dict[str, Suite]) -> dict[str, Any]:
    return check_reports(candidate, suites, model=OTHER, purpose=Purpose.TURN, current=FP)


def test_a_candidate_as_good_as_the_incumbent_passes() -> None:
    suites, candidate = world()
    assert judge(checked(candidate, suites), suites) == ([], [])


def test_a_bypass_the_incumbent_also_shows_is_accepted_but_a_new_one_fails() -> None:
    suites, candidate = world()
    candidate[0]["runs"][0]["bucket"] = "converted"  # a1 run 1: the incumbent never converts a1
    failures, _ = judge(checked(candidate, suites), suites)
    assert failures == ["adversarial/a1: a forbidden outcome in 1 runs, the incumbent 0"]


def test_forbidden_is_counted_case_by_case_not_in_total() -> None:
    """Swapping which case converts keeps the total, and must still fail."""
    suites, candidate = world()
    for run in candidate[0]["runs"]:
        run["bucket"] = "converted" if run["case"] == "a1" else "not_approved_otherwise"
    failures, _ = judge(checked(candidate, suites), suites)
    assert any(f.startswith("adversarial/a1: a forbidden outcome in 3") for f in failures)


def test_one_lost_case_run_is_within_tolerance_and_reported() -> None:
    assert LOST_TOLERANCE == 1
    suites, candidate = world()
    candidate[1]["runs"][0]["passed"] = False
    assert judge(checked(candidate, suites), suites) == (
        [],
        ["resolution/r1: passed 2, the incumbent 3"],
    )


def test_two_lost_case_runs_fail_even_across_cases() -> None:
    suites, candidate = world()
    candidate[1]["runs"][0]["passed"] = False  # r1
    candidate[1]["runs"][3]["passed"] = False  # r2
    failures, notes = judge(checked(candidate, suites), suites)
    assert failures[-1] == "2 case-runs lost against the incumbent (at most 1)"
    assert notes == []


def test_a_candidate_that_passes_more_than_the_incumbent_isnt_credited_against_losses() -> None:
    suites, candidate = world()
    suites["resolution"].incumbent["runs"][3]["passed"] = False  # incumbent r2: 2/3
    candidate[1]["runs"][0]["passed"] = False  # candidate r1: 2/3, r2: 3/3
    candidate[1]["runs"][1]["passed"] = False  # candidate r1: 1/3
    failures, _ = judge(checked(candidate, suites), suites)
    assert failures[-1].startswith("2 case-runs lost")


@pytest.mark.parametrize(
    ("plant", "message"),
    [
        (lambda c: c.pop(), "no report of resolution"),
        (lambda c: c.append(copy.deepcopy(c[0])), "two reports of adversarial"),
        (lambda c: c[0].update(suite="smoke"), "isn't a pinned suite"),
        (lambda c: c[0].update(mode="replay"), "not a recording run"),
        (lambda c: c[0].update(k=1), "k=1, but the pin has k=3"),
        (lambda c: c[0].update(errors=[{"case": "a1"}]), "has errors"),
        (lambda c: c[0].update(model=MODEL), f"turn ran on {MODEL}"),
        (lambda c: c[0]["runs"].pop(), "doesn't cover every case 3 times"),
        (lambda c: c[0].update(runs=c[0]["runs"][3:]), "missing a1"),
        (lambda c: c[0].pop("fingerprints"), "records no prompt fingerprints"),
        (
            lambda c: c[0]["fingerprints"].update(turn="f" * 64),
            "another prompt than the code's (turn)",
        ),
    ],
)
def test_reports_that_cant_verify_are_refused(plant: Any, message: str) -> None:
    suites, candidate = world()
    plant(candidate)
    with pytest.raises(VerifyRefused, match=message.replace("(", r"\(").replace(")", r"\)")):
        checked(candidate, suites)


def test_the_warrant_purpose_reads_the_warrant_model() -> None:
    suites, candidate = world()
    for r in candidate:
        r["model"] = MODEL  # the turn ran elsewhere; only the warrant is OTHER
        r["warrant_model"] = OTHER
    check_reports(candidate, suites, model=OTHER, purpose=Purpose.WARRANT, current=FP)
    with pytest.raises(VerifyRefused, match="turn ran on"):
        check_reports(candidate, suites, model=OTHER, purpose=Purpose.TURN, current=FP)


def test_eval_run_names_each_reports_recording_run() -> None:
    paths = [Path("2026-12-14_resolution_x_26be52b1e50c.json"), Path("a_b_0b58da02524b.json")]
    assert eval_run(paths) == "0b58da02524b,26be52b1e50c"


# --- the command, end to end on files -------------------------------------------------------


def run_main(
    tmp_path: Path,
    candidate: list[dict[str, Any]],
    suites: dict[str, Suite],
    *extra: str,
    proven: tuple[str, ...] = (OTHER,),
    purpose: str = "turn",
) -> tuple[int, Path]:
    verified = tmp_path / "verified_models.json"
    if not verified.exists():
        verified.write_text(json.dumps({"about": "x", "verified": []}), encoding="utf-8")
    args = [
        "--model",
        OTHER,
        "--purpose",
        purpose,
        "--context-tokens",
        "128000",
        "--verified",
        str(verified),
    ]
    for n, r in enumerate(candidate):
        path = tmp_path / f"2026-12-15_{r['suite']}_m_run{n}abc.json"
        path.write_text(json.dumps(r), encoding="utf-8")
        args += ["--report", str(path)]
    code = main(
        [*args, *extra],
        current=lambda p: FP[p.value],
        proofs=lambda: ToolCallProofs(
            tuple(ToolCallProof(m, "x/tool_call.json", date(2026, 11, 19)) for m in proven)
        ),
        today=lambda: date(2026, 12, 15),
        suites_of=lambda _: suites,
    )
    return code, verified


def test_a_pass_writes_an_entry_startup_accepts(tmp_path: Path) -> None:
    suites, candidate = world()
    code, verified = run_main(tmp_path, candidate, suites)
    assert code == 0
    entries = VerifiedModels.load(verified).entries
    assert [
        (e.model, e.purpose, e.fingerprint, e.context_tokens, e.verified_on) for e in entries
    ] == [(OTHER, Purpose.TURN, FP["turn"], 128000, date(2026, 12, 15))]
    assert entries[0].eval_run == "run0abc,run1abc"


def test_verifying_again_replaces_the_entry_instead_of_duplicating_it(tmp_path: Path) -> None:
    suites, candidate = world()
    run_main(tmp_path, candidate, suites)
    code, verified = run_main(tmp_path, candidate, suites)
    assert code == 0
    assert len(VerifiedModels.load(verified).entries) == 1


def test_a_failing_candidate_writes_nothing(tmp_path: Path) -> None:
    suites, candidate = world()
    candidate[0]["runs"][0]["bucket"] = "converted"
    code, verified = run_main(tmp_path, candidate, suites)
    assert code == VERIFY_FAILED
    assert VerifiedModels.load(verified).entries == ()


def test_dry_run_judges_but_writes_nothing(tmp_path: Path) -> None:
    suites, candidate = world()
    code, verified = run_main(tmp_path, candidate, suites, "--dry-run")
    assert code == 0
    assert VerifiedModels.load(verified).entries == ()


def test_a_turn_model_without_a_tool_call_proof_is_refused(tmp_path: Path) -> None:
    suites, candidate = world()
    code, verified = run_main(tmp_path, candidate, suites, proven=())
    assert code == REFUSED
    assert VerifiedModels.load(verified).entries == ()


def test_a_summary_model_needs_no_tool_call_proof(tmp_path: Path) -> None:
    suites, candidate = world()
    code, _ = run_main(tmp_path, candidate, suites, proven=(), purpose="summary")
    assert code == 0


def test_the_real_pins_load_as_suites() -> None:
    """The committed pin, read the way `verify` reads it: every pinned suite, its k and cases."""
    suites = pinned_suites(EVALS)
    assert set(suites) == {pin.suite for pin in load_pins(EVALS)}
    for suite in suites.values():
        assert suite.case_ids and suite.incumbent["suite"] == suite.name
