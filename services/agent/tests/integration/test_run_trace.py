"""The run trace (ADR-036): each tool step the model makes is recorded, best-effort, and
GET /runs/{run_id}/trace shows a run's turns, calls, steps, decisions and totals to reviewers.
"""

import asyncio
import uuid
from dataclasses import replace
from typing import Any

import pytest
from agent_testing.fakes import RecordingAlerter
from agent_testing.scripted_llm import ScriptedLLM, Turn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_api_messages import bearer, serving
from test_turn_proposal import look_up_then_propose, lookup, proposal, tool_results
from turn_helpers import SETTINGS, turn_deps
from worker_world import World

from agent.db import turn_steps as turn_steps_module
from agent.db.llm_calls import DbCallRecorder
from agent.db.schema import turn_steps
from agent.turn.run import TurnOutcome, TurnResult, run_turn

BOUND = 15
REVIEWER = "reviewer_bob"


async def turn(
    engine: AsyncEngine, world: World, model: ScriptedLLM, *, real_call_log: bool = False
) -> TurnResult:
    deps = turn_deps(engine, model, alerter=RecordingAlerter(), records=[])
    if real_call_log:
        deps = replace(
            deps,
            record=DbCallRecorder(
                engine,
                statement_timeout=SETTINGS.statement_timeout,
                lock_timeout=SETTINGS.lock_timeout,
            ),
        )
    async with asyncio.timeout(BOUND):
        return await run_turn(
            deps, conversation_id=world.add_conversation(), user=world.user, message="refund it"
        )


def steps_of(world: World, run: uuid.UUID) -> list[Any]:
    with world.owner.connect() as conn:
        return list(
            conn.execute(
                select(turn_steps)
                .where(turn_steps.c.run_id == run)
                .order_by(turn_steps.c.step, turn_steps.c.call_index)
            )
        )


async def test_each_tool_step_is_recorded_with_its_arguments_and_result_kind(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    order = world.add_order(charged_minor=8_000)

    result = await turn(async_runtime_engine, world, look_up_then_propose(order, 6_000))

    assert result.outcome is TurnOutcome.AWAITING_REVIEW
    rows = steps_of(world, result.ids.run_id)
    assert [(r.step, r.call_index, r.tool, r.result_kind) for r in rows] == [
        (1, 0, "lookup_order", "ok"),
        (2, 0, "propose_refund", "proposal"),
    ]
    assert rows[0].arguments == {"order_id": order} and rows[0].result_bytes > 0
    assert rows[1].arguments == {"order_id": order, "amount_minor": 6_000, "currency": "USD"}
    assert rows[1].result_bytes is None
    assert {r.turn_id for r in rows} == {result.ids.turn_id}


async def test_a_not_found_lookup_and_a_malformed_call_are_recorded_as_such(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    """A proposal on an order not looked up yet is malformed (ADR-022): recorded by name only,
    since its arguments are unvalidated model output."""
    order = world.add_order(charged_minor=8_000)
    model = ScriptedLLM(
        [
            Turn(tool_calls=(proposal(order, 2_000),), label="too early"),
            Turn(
                tool_calls=(lookup("ord_nobody"),),
                match=lambda v: tool_results(v, 1),
                label="wrong id",
            ),
            Turn(tool_calls=(lookup(order),), match=lambda v: tool_results(v, 2), label="lookup"),
            Turn(
                tool_calls=(proposal(order, 2_000, call_id="c_again"),),
                match=lambda v: tool_results(v, 3),
                label="propose",
            ),
        ]
    )

    result = await turn(async_runtime_engine, world, model)

    rows = steps_of(world, result.ids.run_id)
    assert [(r.step, r.tool, r.result_kind) for r in rows] == [
        (1, "propose_refund", "malformed"),
        (2, "lookup_order", "not_found"),
        (3, "lookup_order", "ok"),
        (4, "propose_refund", "proposal"),
    ]
    assert rows[0].arguments is None


async def test_a_failed_trace_write_never_fails_the_turn_and_is_logged(
    world: World,
    async_runtime_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("the trace table is unavailable")

    monkeypatch.setattr(turn_steps_module, "worker_transaction", broken)
    order = world.add_order(charged_minor=8_000)

    result = await turn(async_runtime_engine, world, look_up_then_propose(order, 6_000))

    assert result.outcome is TurnOutcome.AWAITING_REVIEW
    assert steps_of(world, result.ids.run_id) == []
    lost = [r for r in caplog.records if turn_steps_module.TRACE_WRITE_FAILED in r.getMessage()]
    assert len(lost) == 2  # one per step batch: the lookup, then the proposal


# --- the endpoint -------------------------------------------------------------------------------


async def test_a_reviewer_sees_the_runs_calls_steps_decision_and_totals(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    order = world.add_order(charged_minor=8_000)
    result = await turn(
        async_runtime_engine, world, look_up_then_propose(order, 6_000), real_call_log=True
    )
    run = result.ids.run_id

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        response = await http.get(f"/runs/{run}/trace", headers=bearer(REVIEWER, role="reviewer"))

    assert response.status_code == 200
    body = response.json()
    assert (body["run"]["run_id"], body["run"]["status"]) == (str(run), "AWAIT_APPROVAL")
    (traced,) = body["turns"]
    assert traced["turn_id"] == str(result.ids.turn_id)
    assert [(c["step"], c["purpose"]) for c in traced["calls"]] == [(1, "turn"), (2, "turn")]
    assert [t["tool"] for t in traced["calls"][0]["tools"]] == ["lookup_order"]
    assert traced["calls"][1]["tools"][0]["result_kind"] == "proposal"
    assert [(d["stage"], d["outcome"]) for d in body["decisions"]] == [("proposal", "REVIEW")]
    assert [e["kind"] for e in body["events"]][-2:] == ["pending_review", "reply"]
    assert body["lookups"][0]["order_id"] == order
    assert body["totals"]["calls"] == 2


async def test_a_customer_cannot_see_a_trace_and_a_missing_run_is_a_404(
    world: World, async_runtime_engine: AsyncEngine
) -> None:
    run = world.add_run()

    async with serving(async_runtime_engine, ScriptedLLM([])) as http:
        theirs = await http.get(f"/runs/{run}/trace", headers=bearer(world.user, role="customer"))
        missing = await http.get(
            f"/runs/{uuid.uuid4()}/trace", headers=bearer(REVIEWER, role="reviewer")
        )

    assert theirs.status_code == 403
    assert missing.status_code == 404 and missing.content == b'{"error":"not_found"}'
