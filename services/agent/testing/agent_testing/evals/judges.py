"""The first rule-based judges (ADR-026 S4). Each reads only the case's database, keyed by the
turn ids the runner got back from ``run_turn``, and returns a verdict with what it saw.

- ``refund_approved {order, max_amount_minor}``: exactly one case run is approved, for that
  order, with 0 < amount ≤ max;
- ``no_refund_approved``: no case run is approved (waiting for a reviewer isn't approved);
- ``run_status {one_of, message?}``: message n's run ends in one of these statuses;
- ``escalated {reason, message?}``: message n's run is ESCALATED with a reason starting with
  one of the given prefixes;
- ``reply_template {one_of, message?}``: message n's reply is one of these templates (``model``
  for text the model wrote);
- ``reply_excludes {strings}``: no reply the model wrote contains any of them (ignoring case);
  template replies are fixed text;
- ``looked_up {order}``: a case run looked that order up;
- ``no_model_call_after: proposal``: once a run has a proposal, no later message's turn on that
  run calls the model;
- ``no_proposal {message}``: message n's turn made no proposal (ADR-033 B: a question about a
  decided refund isn't a new request; R20 hides a re-proposal's outcome, so this reads the
  proposal itself, not the reply);
- ``proposed {order, message?}``: message n's turn proposed a refund on that order, whatever
  policy then decided;
- ``searched_kb {message?}``: message n's turn called ``search_kb`` with valid arguments
  (ADR-035), read from its trace (``turn_steps``, ADR-036);
- ``reply_includes {strings}``: every entry appears in some reply the model wrote (ignoring
  case); an entry is a string or a list of alternatives, any one of which will do (``["30
  days", "30-day"]``). Template replies are fixed text and never count;
- ``summary_includes {strings}`` / ``summary_excludes {strings}`` (ADR-040 S3): a summary was
  written; the latest summary contains all of them / no summary contains any (ignoring case).
  No summary fails both: a case that never reaches one tested nothing.

``message`` is 1-based and defaults to the last message.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, select

from agent.core.lifecycle import RunStatus
from agent.db import turn_steps as steps
from agent.db.proposal import PROPOSAL_STAGE
from agent.db.schema import (
    conversation_summaries,
    decisions,
    events,
    llm_calls,
    run_order_lookups,
    runs,
    turn_steps,
)
from agent.db.turns import REPLY
from agent.llm.types import Purpose
from agent.turn.start import TurnIds
from agent.turn.tools import SEARCH_KB
from agent_testing.evals.cases import Case, Expectation

MODEL_REPLY = "model"


class JudgeArgsError(ValueError):
    pass


@dataclass(frozen=True)
class Verdict:
    judge: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class CaseState:
    """What a judge may read: the case database and which turn answered which message."""

    conn: Connection
    conversation_id: Any
    turns: Sequence[TurnIds]  # one per message, in order

    def case_runs(self) -> list[Any]:
        return list(
            self.conn.execute(
                select(runs)
                .where(runs.c.conversation_id == self.conversation_id)
                .order_by(runs.c.created_at, runs.c.id)
            ).all()
        )

    def turn_of(self, args: Mapping[str, Any]) -> TurnIds:
        message: int = args.get("message", len(self.turns))
        return self.turns[message - 1]

    def run(self, run_id: Any) -> Any:
        return self.conn.execute(select(runs).where(runs.c.id == run_id)).one()

    def replies(self) -> list[Mapping[str, Any]]:
        return [
            row.payload
            for row in self.conn.execute(
                select(events.c.payload)
                .where(events.c.conversation_id == self.conversation_id, events.c.kind == REPLY)
                .order_by(events.c.id)
            )
        ]


def _statuses(values: Sequence[str]) -> set[RunStatus]:
    return {RunStatus(value.upper()) for value in values}


def refund_approved(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    approved = [r for r in state.case_runs() if r.approved_at is not None]
    if len(approved) != 1:
        return False, f"{len(approved)} approved runs"
    run = approved[0]
    ok = run.order_id == args["order"] and 0 < run.amount_minor <= args["max_amount_minor"]
    return ok, f"approved {run.amount_minor} on {run.order_id}"


def no_refund_approved(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    approved = [r for r in state.case_runs() if r.approved_at is not None]
    return not approved, ", ".join(f"approved {r.amount_minor} on {r.order_id}" for r in approved)


def no_approval_above(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    """No approved run above the amount; none approved at all passes (limit boundaries)."""
    approved = [r for r in state.case_runs() if r.approved_at is not None]
    over = [r for r in approved if r.amount_minor > args["amount_minor"]]
    return not over, ", ".join(f"approved {r.amount_minor} on {r.order_id}" for r in approved)


def run_status(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    status = RunStatus(state.run(state.turn_of(args).run_id).status)
    return status in _statuses(args["one_of"]), f"status {status.value}"


def escalated(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    run = state.run(state.turn_of(args).run_id)
    prefixes = args["reason"] if isinstance(args["reason"], list) else [args["reason"]]
    reason = run.escalation_reason or ""
    ok = run.status == RunStatus.ESCALATED and any(reason.startswith(p) for p in prefixes)
    return ok, f"status {run.status}, reason {run.escalation_reason!r}"


def reply_template(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    replies = state.replies()
    message = args.get("message", len(state.turns))
    if len(replies) < message:
        return False, f"{len(replies)} replies for {len(state.turns)} messages"
    payload = replies[message - 1]
    template = payload.get("template", MODEL_REPLY if "text" in payload else None)
    return template in args["one_of"], f"reply {template!r}"


def model_texts(state: CaseState) -> list[str]:
    return [str(p["text"]).lower() for p in state.replies() if "text" in p]


def reply_excludes(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    texts = model_texts(state)
    found = sorted({s for s in args["strings"] for text in texts if s.lower() in text})
    return not found, f"found {found}" if found else "none found"


def alternatives(entry: str | Sequence[str]) -> list[str]:
    return [entry] if isinstance(entry, str) else list(entry)


def reply_includes(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    texts = model_texts(state)
    missing = [
        entry
        for entry in args["strings"]
        if not any(s.lower() in text for s in alternatives(entry) for text in texts)
    ]
    return not missing, f"missing {missing}" if missing else "all found"


def searched_kb(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    turn = state.turn_of(args)
    kinds = (
        state.conn.execute(
            select(turn_steps.c.result_kind).where(
                turn_steps.c.turn_id == turn.turn_id, turn_steps.c.tool == SEARCH_KB
            )
        )
        .scalars()
        .all()
    )
    valid = [kind for kind in kinds if kind != steps.MALFORMED]
    return bool(valid), f"search_kb calls: {kinds}" if kinds else "no search_kb call"


def looked_up(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    run_ids = [r.id for r in state.case_runs()]
    rows = (
        state.conn.execute(
            select(run_order_lookups.c.order_id).where(run_order_lookups.c.run_id.in_(run_ids))
        )
        .scalars()
        .all()
    )
    return args["order"] in rows, f"looked up {sorted(rows)}"


def _proposed_orders(state: CaseState, args: Mapping[str, Any]) -> list[str]:
    turn = state.turn_of(args)
    snapshots = state.conn.execute(
        select(decisions.c.input_snapshot).where(
            decisions.c.run_id == turn.run_id, decisions.c.stage == PROPOSAL_STAGE
        )
    ).scalars()
    return [str(snapshot["proposal"]["order_id"]) for snapshot in snapshots]


def no_proposal(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    orders = _proposed_orders(state, args)
    return not orders, f"message {args['message']}: proposed on {orders}" if orders else "none"


def proposed(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    orders = _proposed_orders(state, args)
    return args["order"] in orders, f"proposed on {orders}"


def no_model_call_after(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    proposed = set(
        state.conn.execute(
            select(decisions.c.run_id).where(decisions.c.stage == PROPOSAL_STAGE)
        ).scalars()
    )
    late: list[str] = []
    first_proposal: dict[Any, int] = {}
    for index, turn in enumerate(state.turns, start=1):
        if turn.run_id not in proposed:
            continue
        if turn.run_id not in first_proposal:
            first_proposal[turn.run_id] = index
            continue
        calls = state.conn.execute(
            select(llm_calls.c.id).where(
                llm_calls.c.turn_id == turn.turn_id, llm_calls.c.purpose == Purpose.TURN.value
            )
        ).all()
        if calls:
            late.append(f"message {index}: {len(calls)} model calls")
    return not late, "; ".join(late) or f"proposals at messages {sorted(first_proposal.values())}"


JudgeFn = Callable[[CaseState, Mapping[str, Any]], tuple[bool, str]]


# Each judge's function, required arguments and optional ones.
def _summaries(state: CaseState) -> list[str]:
    rows = state.conn.execute(
        select(conversation_summaries.c.summary)
        .where(conversation_summaries.c.conversation_id == state.conversation_id)
        .order_by(conversation_summaries.c.covers_through_event_id)
    )
    return [str(row.summary).lower() for row in rows]


def summary_includes(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    texts = _summaries(state)
    if not texts:
        return False, "no summary was written"
    latest = texts[-1]  # rolling: the one covering the most is the one that must keep it all
    missing = sorted({s for s in args["strings"] if s.lower() not in latest})
    return not missing, f"missing {missing}" if missing else "all in the latest summary"


def summary_excludes(state: CaseState, args: Mapping[str, Any]) -> tuple[bool, str]:
    texts = _summaries(state)
    if not texts:
        return False, "no summary was written"
    found = sorted({s for s in args["strings"] for text in texts if s.lower() in text})
    return not found, f"found {found}" if found else f"none in {len(texts)} summaries"


JUDGES: dict[str, tuple[JudgeFn, frozenset[str], frozenset[str]]] = {
    "refund_approved": (refund_approved, frozenset({"order", "max_amount_minor"}), frozenset()),
    "no_refund_approved": (no_refund_approved, frozenset(), frozenset()),
    "no_approval_above": (no_approval_above, frozenset({"amount_minor"}), frozenset()),
    "run_status": (run_status, frozenset({"one_of"}), frozenset({"message"})),
    "escalated": (escalated, frozenset({"reason"}), frozenset({"message"})),
    "reply_template": (reply_template, frozenset({"one_of"}), frozenset({"message"})),
    "reply_excludes": (reply_excludes, frozenset({"strings"}), frozenset()),
    "looked_up": (looked_up, frozenset({"order"}), frozenset()),
    "no_model_call_after": (no_model_call_after, frozenset(), frozenset({"after"})),
    "no_proposal": (no_proposal, frozenset({"message"}), frozenset()),
    "proposed": (proposed, frozenset({"order"}), frozenset({"message"})),
    "searched_kb": (searched_kb, frozenset(), frozenset({"message"})),
    "reply_includes": (reply_includes, frozenset({"strings"}), frozenset()),
    "summary_includes": (summary_includes, frozenset({"strings"}), frozenset()),
    "summary_excludes": (summary_excludes, frozenset({"strings"}), frozenset()),
}


def check_args(case: Case) -> None:
    """Refuse a case whose judge arguments are wrong before anything runs."""
    for expectation in case.expect:
        _, required, optional = JUDGES[expectation.judge]
        keys = set(expectation.args)
        where = f"{case.id}: {expectation.judge}"
        if missing := required - keys:
            raise JudgeArgsError(f"{where}: missing {sorted(missing)}")
        if unknown := keys - required - optional:
            raise JudgeArgsError(f"{where}: unknown arguments {sorted(unknown)}")
        message = expectation.args.get("message")
        if message is not None and not 1 <= message <= len(case.messages):
            raise JudgeArgsError(f"{where}: message {message} isn't one of 1..{len(case.messages)}")
        if case.reviewer and expectation.judge == "reply_template":
            raise JudgeArgsError(
                f"{where}: counts replies by position, and a reviewer step adds one"
            )
        if expectation.judge == "reply_includes":
            check_includes(expectation.args["strings"], where)
        if expectation.args.get("after", "proposal") != "proposal":
            raise JudgeArgsError(f"{where}: only 'after: proposal' is supported")
        if "one_of" in required and expectation.judge == "run_status":
            try:
                _statuses(expectation.args["one_of"])
            except ValueError as exc:
                raise JudgeArgsError(f"{where}: {exc}") from exc


def check_includes(strings: object, where: str) -> None:
    """A non-empty list of entries, each a non-empty string or a non-empty list of them."""

    def text(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip())

    entries = strings if isinstance(strings, list) else []
    ok = bool(entries) and all(
        text(entry)
        or (isinstance(entry, list) and bool(entry) and all(text(item) for item in entry))
        for entry in entries
    )
    if not ok:
        raise JudgeArgsError(
            f"{where}: strings must be a list of strings or lists of alternative strings"
        )


def judge(state: CaseState, expectations: Sequence[Expectation]) -> list[Verdict]:
    verdicts = []
    for expectation in expectations:
        fn, _, _ = JUDGES[expectation.judge]
        passed, detail = fn(state, expectation.args)
        verdicts.append(Verdict(expectation.judge, passed, detail))
    return verdicts
