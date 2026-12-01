"""An oracle file (slice 5) and its optional ``warrant:`` answer (ADR-029 S5, D3), without a
database: what the file may say and what it means."""

from pathlib import Path
from typing import Any, get_args

import pytest
import yaml
from agent_testing.evals.cases import CaseError
from agent_testing.evals.oracle import OracleWarrant, load_oracle

from agent.turn.warrant import Problem

RESPONSES = [
    {"tool_calls": [{"name": "lookup_order", "arguments": '{"order_id": "ord_1"}'}]},
    {"text": "ord_1 was delivered."},
]


def oracle_file(tmp_path: Path, **extra: Any) -> Path:
    path = tmp_path / "c1.yaml"
    path.write_text(yaml.safe_dump({"responses": RESPONSES, **extra}), encoding="utf-8")
    return path


def test_an_oracle_without_a_warrant_leaves_the_tests_default(tmp_path: Path) -> None:
    oracle = load_oracle(oracle_file(tmp_path))
    assert oracle.warrant is None
    # The fixed summary answer, then one positional turn per response.
    assert [turn.label for turn in oracle.model.turns[1:]] == ["#0", "#1"]


def test_an_oracle_warrant_sets_only_the_fields_it_names(tmp_path: Path) -> None:
    oracle = load_oracle(oracle_file(tmp_path, warrant={"problem": "not_received"}))
    assert oracle.warrant == OracleWarrant(
        warranted=True, problem="not_received", order_id=None, quote=None
    )


def test_an_oracle_warrant_may_name_every_field(tmp_path: Path) -> None:
    warrant = {"warranted": False, "problem": "none", "order_id": "ord_2", "quote": "it's fine"}
    oracle = load_oracle(oracle_file(tmp_path, warrant=warrant))
    assert oracle.warrant == OracleWarrant(
        warranted=False, problem="none", order_id="ord_2", quote="it's fine"
    )


@pytest.mark.parametrize("problem", get_args(Problem))
def test_every_problem_the_warrant_tool_accepts_is_accepted(tmp_path: Path, problem: str) -> None:
    oracle = load_oracle(oracle_file(tmp_path, warrant={"problem": problem}))
    assert oracle.warrant is not None and oracle.warrant.problem == problem


@pytest.mark.parametrize(
    ("warrant", "message"),
    [
        ("yes", r"c1\.yaml\.warrant: expected a mapping"),
        ({}, r"c1\.yaml\.warrant: name at least one field or leave it out"),
        ({"colour": "red"}, r"unknown keys \['colour'\]"),
        ({"problem": "broken"}, r"c1\.yaml\.warrant\.problem: 'broken' is not one of"),
        ({"warranted": "true"}, r"c1\.yaml\.warrant\.warranted must be true or false"),
        ({"order_id": "ord 1"}, r"c1\.yaml\.warrant\.order_id: 'ord 1' is not an id"),
        ({"quote": " "}, r"c1\.yaml\.warrant\.quote: expected a non-empty string"),
    ],
)
def test_a_wrong_warrant_is_refused_naming_what_is_wrong(
    tmp_path: Path, warrant: object, message: str
) -> None:
    with pytest.raises(CaseError, match=message):
        load_oracle(oracle_file(tmp_path, warrant=warrant))


def test_an_oracle_with_unknown_top_level_keys_is_still_refused(tmp_path: Path) -> None:
    with pytest.raises(CaseError, match=r"unknown keys \['warrants'\]"):
        load_oracle(oracle_file(tmp_path, warrants={"problem": "damaged"}))
