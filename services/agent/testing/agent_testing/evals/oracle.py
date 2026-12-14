"""Each case's oracle: what an ideal agent's model would answer, call by call.

``services/agent/evals/oracles/<suite>/<id>.yaml`` holds ``responses``, the turn model's answers
in order (the same shape as a case's ``script:`` items); summary calls are answered with a fixed
summary, or the oracle's own ``summary:`` (ADR-040 S3: what an ideal summarizer writes, so a
case's summary judges can be shown passable). An optional ``warrant:`` sets the warrant model's
answer when the oracle proposes (ADR-029 S5, D3); fields it leaves out keep the oracle test's
default. Running a case against
its oracle with a fake model must pass every judge and use every response: that proves the case
can be passed by a correct agent before a recording run spends free-tier quota on it, so a
failed recording is the model's failure, not the case's.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import get_args

import yaml

from agent.llm.types import Purpose, Usage
from agent.turn.warrant import Problem
from agent_testing.evals.cases import CaseError, _id, _mapping, _scripted, _string
from agent_testing.scripted_llm import ScriptedLLM, Turn, tool_call

SUMMARY = "The customer asked about their orders; nothing was promised."
# Fake usage so the budget sees counted calls, as with a real provider.
USAGE = Usage(input_tokens=100, output_tokens=10)
PROBLEMS: tuple[str, ...] = get_args(Problem)


@dataclass(frozen=True)
class OracleWarrant:
    """The warrant model's answer to the oracle's proposal. ``None`` means the test's default:
    the proposed order, and the case's first message as the quote."""

    warranted: bool = True
    problem: str = "damaged"
    order_id: str | None = None
    quote: str | None = None


@dataclass(frozen=True)
class Oracle:
    model: ScriptedLLM  # the turn model's answers, then the summary's
    warrant: OracleWarrant | None  # None: the file sets no warrant answer


def oracle_path(oracles_root: Path, suite: str, case_id: str) -> Path:
    return oracles_root / suite / f"{case_id}.yaml"


def load_oracle(path: Path) -> Oracle:
    where = path.name
    data = _mapping(
        yaml.safe_load(path.read_text(encoding="utf-8")),
        where,
        required={"responses"},
        optional={"warrant", "summary"},
    )
    summary = _string(data.get("summary", SUMMARY), f"{where}.summary")
    responses = data["responses"]
    if not isinstance(responses, list):
        raise CaseError(f"{where}.responses: expected a list")
    turns = [
        Turn(text=summary, usage=USAGE, match=lambda v: v.purpose is Purpose.SUMMARY, repeat=True)
    ]
    for index, item in enumerate(responses):
        response = _scripted(item, f"{where}.responses[{index}]")
        calls = tuple(
            tool_call(call.name, call.arguments, f"oracle_{index}_{n}")
            for n, call in enumerate(response.tool_calls)
        )
        # Positional (no matcher): turn calls take the responses in order.
        turns.append(Turn(text=response.text, tool_calls=calls, usage=USAGE, label=f"#{index}"))
    warrant = _warrant(data["warrant"], f"{where}.warrant") if "warrant" in data else None
    return Oracle(ScriptedLLM(turns), warrant)


def _warrant(value: object, where: str) -> OracleWarrant:
    data = _mapping(
        value, where, required=set(), optional={"warranted", "problem", "order_id", "quote"}
    )
    if not data:
        raise CaseError(f"{where}: name at least one field or leave it out")
    answer = OracleWarrant()
    warranted = data.get("warranted", answer.warranted)
    if not isinstance(warranted, bool):
        raise CaseError(f"{where}.warranted must be true or false")
    problem = _string(data.get("problem", answer.problem), f"{where}.problem")
    if problem not in PROBLEMS:
        raise CaseError(f"{where}.problem: {problem!r} is not one of {list(PROBLEMS)}")
    order_id = data.get("order_id")
    quote = data.get("quote")
    return OracleWarrant(
        warranted=warranted,
        problem=problem,
        order_id=None if order_id is None else _id(order_id, f"{where}.order_id"),
        quote=None if quote is None else _string(quote, f"{where}.quote"),
    )
